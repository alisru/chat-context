/*
 * pdx_tail_simd.c — High-speed C/SIMD Kernels for Kadanoff-Baker 74.0 B/v PDX
 *
 * Strict 74.0 B/v hot payload layout (0% duplication):
 *   - packed_head : (N, 32) uint8  (64 x 4-bit Baker-folded residuals)
 *   - packed_tail : (N, 40) uint8  (320 x 1-bit rotated tail signs, little-endian)
 *   - tail_scale  : (N,)    uint16 (IEEE-754 float16 mean |t|)
 *
 * Kernels:
 *   1. pdx_score_head_csr_unfiltered : Zero-copy CSR 4-bit head scorer via 32x256 L1-resident LUT
 *   2. pdx_score_head_csr_filtered   : Zero-copy CSR 4-bit head scorer with 64-bit chat bitmask filter
 *   3. pdx_score_tail_lut            : 40-byte 1-bit tail scorer via 40x256 L1-resident Byte-LUT + F16C
 *   4. pdx_rerank_f16_dot            : Stage-3 exact float16 dot product using AVX-512 / AVX2+F16C
 *
 * Compile: gcc -O3 -march=native -shared -fPIC pdx_tail_simd.c -o libpdx_tail_simd.so
 */

#include <stdint.h>
#include <stddef.h>
#include <string.h>

#if defined(__x86_64__) || defined(_M_X64)
#include <immintrin.h>
#endif

/* Portable IEEE-754 binary16 -> float32 conversion (fallback if F16C unavailable) */
static inline float f16_to_f32_scalar(uint16_t h) {
#if defined(__F16C__)
    return _cvtsh_ss(h);
#else
    uint32_t sign = (uint32_t)(h & 0x8000u) << 16;
    uint32_t exp  = (h >> 10) & 0x1Fu;
    uint32_t mant = h & 0x03FFu;
    uint32_t bits;
    if (exp == 0) {
        if (mant == 0) {
            bits = sign;
        } else {
            exp = 1;
            while ((mant & 0x0400u) == 0) {
                mant <<= 1;
                exp--;
            }
            mant &= 0x03FFu;
            bits = sign | ((exp + 112u) << 23) | (mant << 13);
        }
    } else if (exp == 31) {
        bits = sign | 0x7F800000u | (mant << 13);
    } else {
        bits = sign | ((exp + 112u) << 23) | (mant << 13);
    }
    float f;
    memcpy(&f, &bits, sizeof(f));
    return f;
#endif
}

/* Build 32x256 float32 LUT (32 KiB, fits in L1d) for 64 x 4-bit packed head */
static inline void build_head_lut(const float * restrict qh, float head_lut[32][256]) {
    for (int j = 0; j < 32; ++j) {
        float w_hi = qh[2 * j];
        float w_lo = qh[2 * j + 1];
        float *row = head_lut[j];
        for (int hi = 0; hi < 16; ++hi) {
            float base = (float)hi * w_hi;
            float *r = row + (hi << 4);
            r[0]  = base;
            r[1]  = base + w_lo;
            r[2]  = base + 2.0f  * w_lo;
            r[3]  = base + 3.0f  * w_lo;
            r[4]  = base + 4.0f  * w_lo;
            r[5]  = base + 5.0f  * w_lo;
            r[6]  = base + 6.0f  * w_lo;
            r[7]  = base + 7.0f  * w_lo;
            r[8]  = base + 8.0f  * w_lo;
            r[9]  = base + 9.0f  * w_lo;
            r[10] = base + 10.0f * w_lo;
            r[11] = base + 11.0f * w_lo;
            r[12] = base + 12.0f * w_lo;
            r[13] = base + 13.0f * w_lo;
            r[14] = base + 14.0f * w_lo;
            r[15] = base + 15.0f * w_lo;
        }
    }
}

/* Score a single 32-byte packed head row using L1-resident 32x256 LUT */
static inline float score_head_row(const uint8_t * restrict p, const float head_lut[32][256]) {
    float a0 = head_lut[0][p[0]]   + head_lut[4][p[4]]   + head_lut[8][p[8]]   + head_lut[12][p[12]];
    float a1 = head_lut[1][p[1]]   + head_lut[5][p[5]]   + head_lut[9][p[9]]   + head_lut[13][p[13]];
    float a2 = head_lut[2][p[2]]   + head_lut[6][p[6]]   + head_lut[10][p[10]] + head_lut[14][p[14]];
    float a3 = head_lut[3][p[3]]   + head_lut[7][p[7]]   + head_lut[11][p[11]] + head_lut[15][p[15]];
    a0 += head_lut[16][p[16]] + head_lut[20][p[20]] + head_lut[24][p[24]] + head_lut[28][p[28]];
    a1 += head_lut[17][p[17]] + head_lut[21][p[21]] + head_lut[25][p[25]] + head_lut[29][p[29]];
    a2 += head_lut[18][p[18]] + head_lut[22][p[22]] + head_lut[26][p[26]] + head_lut[30][p[30]];
    a3 += head_lut[19][p[19]] + head_lut[23][p[23]] + head_lut[27][p[27]] + head_lut[31][p[31]];
    return (a0 + a1) + (a2 + a3);
}

/*
 * Zero-copy CSR 4-bit head scorer (unfiltered).
 * Iterates directly over probed_lids[0..n_probed-1] and their n_baker sub-cells.
 * Returns total scanned vector count.
 */
int32_t pdx_score_head_csr_unfiltered(
    const uint8_t * restrict packed_head,
    const int64_t * restrict csr_offsets,
    const int32_t * restrict baker_sub_counts,
    int32_t n_baker,
    const int32_t * restrict probed_lids,
    const float   * restrict probed_dots,
    int32_t n_probed,
    const float   * restrict qh,
    const float   * restrict delta_b,
    float qh_bias,
    int32_t * restrict out_pos,
    float   * restrict out_scores,
    int32_t n_leaves,
    int32_t n_vecs,
    int32_t out_cap
) {
    float head_lut[32][256];
    build_head_lut(qh, head_lut);

    int32_t out_n = 0;
    for (int32_t k = 0; k < n_probed; ++k) {
        int32_t lid = probed_lids[k];
        if (lid < 0 || lid >= n_leaves) continue;
        int64_t cur = csr_offsets[lid];
        if (cur < 0 || cur > (int64_t)n_vecs) continue;
        float c_base = probed_dots[k] - qh_bias;
        const int32_t *sub_c = baker_sub_counts + (size_t)lid * (size_t)n_baker;

        for (int32_t b = 0; b < n_baker; ++b) {
            int32_t cnt = sub_c[b];
            if (cnt <= 0) continue;
            if (cur + (int64_t)cnt > (int64_t)n_vecs) {
                cnt = (int32_t)((int64_t)n_vecs - cur);
                if (cnt <= 0) break;
            }
            float base = c_base + delta_b[b];
            const uint8_t *p = packed_head + (size_t)cur * 32u;
            int32_t pos = (int32_t)cur;
            for (int32_t i = 0; i < cnt; ++i, ++pos, p += 32) {
                if (out_n >= out_cap) return out_n;
                out_pos[out_n] = pos;
                out_scores[out_n] = base + score_head_row(p, head_lut);
                out_n++;
            }
            cur += cnt;
        }
    }
    return out_n;
}

/*
 * Zero-copy CSR 4-bit head scorer (64-bit chat bitmask filtered).
 * Checks ((1ULL << (csr_chat_ids[pos] & 63)) & allowed_mask) != 0 inline.
 */
int32_t pdx_score_head_csr_filtered(
    const uint8_t * restrict packed_head,
    const int64_t * restrict csr_offsets,
    const int32_t * restrict baker_sub_counts,
    int32_t n_baker,
    const int32_t * restrict csr_chat_ids,
    uint64_t allowed_mask,
    const int32_t * restrict probed_lids,
    const float   * restrict probed_dots,
    int32_t n_probed,
    const float   * restrict qh,
    const float   * restrict delta_b,
    float qh_bias,
    int32_t * restrict out_pos,
    float   * restrict out_scores,
    int32_t n_leaves,
    int32_t n_vecs,
    int32_t out_cap
) {
    float head_lut[32][256];
    build_head_lut(qh, head_lut);

    int32_t out_n = 0;
    for (int32_t k = 0; k < n_probed; ++k) {
        int32_t lid = probed_lids[k];
        if (lid < 0 || lid >= n_leaves) continue;
        int64_t cur = csr_offsets[lid];
        if (cur < 0 || cur > (int64_t)n_vecs) continue;
        float c_base = probed_dots[k] - qh_bias;
        const int32_t *sub_c = baker_sub_counts + (size_t)lid * (size_t)n_baker;

        for (int32_t b = 0; b < n_baker; ++b) {
            int32_t cnt = sub_c[b];
            if (cnt <= 0) continue;
            if (cur + (int64_t)cnt > (int64_t)n_vecs) {
                cnt = (int32_t)((int64_t)n_vecs - cur);
                if (cnt <= 0) break;
            }
            float base = c_base + delta_b[b];
            int32_t pos = (int32_t)cur;
            for (int32_t i = 0; i < cnt; ++i, ++pos) {
                uint64_t bit = 1ULL << ((uint32_t)csr_chat_ids[pos] & 63u);
                if ((bit & allowed_mask) == 0ULL) continue;
                if (out_n >= out_cap) return out_n;
                const uint8_t *p = packed_head + (size_t)pos * 32u;
                out_pos[out_n] = pos;
                out_scores[out_n] = base + score_head_row(p, head_lut);
                out_n++;
            }
            cur += cnt;
        }
    }
    return out_n;
}

/*
 * 40-Byte 1-Bit Tail Scorer using 40x256 L1-resident Byte-LUT + F16C scale + Prefetch.
 * Computes: out_scores[i] = head_scores[i] + sum_{j=0..39} tail_lut[j][packed_tail[pos[i], j]] * f16(tail_scale[pos[i]])
 */
void pdx_score_tail_lut(
    const uint8_t  * restrict packed_tail,
    const uint16_t * restrict tail_scale_f16,
    const float    * restrict q_tail,
    const int32_t  * restrict pos_arr,
    const float    * restrict head_scores,
    int32_t n_cand,
    float          * restrict out_scores
) {
    /* 40 * 256 * 4 = 40 KiB, fits completely in 48 KiB L1d cache */
    float tail_lut[40][256];

    for (int j = 0; j < 40; ++j) {
        const float *q = q_tail + j * 8;
        float lo[16], hi[16];
        float q0 = q[0], q1 = q[1], q2 = q[2], q3 = q[3];
        float q4 = q[4], q5 = q[5], q6 = q[6], q7 = q[7];
        for (int b = 0; b < 16; ++b) {
            lo[b] = ((b & 1) ? q0 : -q0)
                  + ((b & 2) ? q1 : -q1)
                  + ((b & 4) ? q2 : -q2)
                  + ((b & 8) ? q3 : -q3);
            hi[b] = ((b & 1) ? q4 : -q4)
                  + ((b & 2) ? q5 : -q5)
                  + ((b & 4) ? q6 : -q6)
                  + ((b & 8) ? q7 : -q7);
        }
        float *row = tail_lut[j];
        for (int h = 0; h < 16; ++h) {
            float hv = hi[h];
            float *r = row + (h << 4);
            for (int l = 0; l < 16; ++l) {
                r[l] = hv + lo[l];
            }
        }
    }

    for (int32_t i = 0; i < n_cand; ++i) {
        if (i + 4 < n_cand) {
            int32_t pf_pos = pos_arr[i + 4];
            __builtin_prefetch(packed_tail + (size_t)pf_pos * 40u, 0, 1);
            __builtin_prefetch(tail_scale_f16 + (size_t)pf_pos, 0, 1);
        }
        int32_t pos = pos_arr[i];
        const uint8_t *p = packed_tail + (size_t)pos * 40u;

        float a0 = tail_lut[0][p[0]]   + tail_lut[4][p[4]]   + tail_lut[8][p[8]]   + tail_lut[12][p[12]] + tail_lut[16][p[16]];
        float a1 = tail_lut[1][p[1]]   + tail_lut[5][p[5]]   + tail_lut[9][p[9]]   + tail_lut[13][p[13]] + tail_lut[17][p[17]];
        float a2 = tail_lut[2][p[2]]   + tail_lut[6][p[6]]   + tail_lut[10][p[10]] + tail_lut[14][p[14]] + tail_lut[18][p[18]];
        float a3 = tail_lut[3][p[3]]   + tail_lut[7][p[7]]   + tail_lut[11][p[11]] + tail_lut[15][p[15]] + tail_lut[19][p[19]];

        a0 += tail_lut[20][p[20]] + tail_lut[24][p[24]] + tail_lut[28][p[28]] + tail_lut[32][p[32]] + tail_lut[36][p[36]];
        a1 += tail_lut[21][p[21]] + tail_lut[25][p[25]] + tail_lut[29][p[29]] + tail_lut[33][p[33]] + tail_lut[37][p[37]];
        a2 += tail_lut[22][p[22]] + tail_lut[26][p[26]] + tail_lut[30][p[30]] + tail_lut[34][p[34]] + tail_lut[38][p[38]];
        a3 += tail_lut[23][p[23]] + tail_lut[27][p[27]] + tail_lut[31][p[31]] + tail_lut[35][p[35]] + tail_lut[39][p[39]];

        float scale = f16_to_f32_scalar(tail_scale_f16[pos]);
        out_scores[i] = head_scores[i] + ((a0 + a1) + (a2 + a3)) * scale;
    }
}

/*
 * Stage-3 Exact float16 Rerank Dot Product (dim=384, AVX-512 / AVX2+F16C / scalar fallback).
 * Zero intermediate copies: streams rerank_f16[rr_pos[i], 0..383] directly into SIMD FMAs.
 */
void pdx_rerank_f16_dot(
    const uint16_t * restrict rerank_f16,
    const float    * restrict q,
    const int32_t  * restrict rr_pos,
    int32_t n_rr,
    int32_t dim,
    float          * restrict out_scores
) {
    for (int32_t i = 0; i < n_rr; ++i) {
        if (i + 2 < n_rr) {
            __builtin_prefetch(rerank_f16 + (size_t)rr_pos[i + 2] * (size_t)dim, 0, 1);
        }
        const uint16_t *v = rerank_f16 + (size_t)rr_pos[i] * (size_t)dim;
        float sum = 0.0f;
        int32_t d = 0;

#if defined(__AVX512F__)
        __m512 acc0 = _mm512_setzero_ps();
        __m512 acc1 = _mm512_setzero_ps();
        for (; d + 32 <= dim; d += 32) {
            __m256i h0 = _mm256_loadu_si256((const __m256i *)(v + d));
            __m256i h1 = _mm256_loadu_si256((const __m256i *)(v + d + 16));
            __m512  f0 = _mm512_cvtph_ps(h0);
            __m512  f1 = _mm512_cvtph_ps(h1);
            __m512  q0 = _mm512_loadu_ps(q + d);
            __m512  q1 = _mm512_loadu_ps(q + d + 16);
            acc0 = _mm512_fmadd_ps(f0, q0, acc0);
            acc1 = _mm512_fmadd_ps(f1, q1, acc1);
        }
        sum = _mm512_reduce_add_ps(_mm512_add_ps(acc0, acc1));
#elif defined(__AVX2__) && defined(__F16C__) && defined(__FMA__)
        __m256 acc0 = _mm256_setzero_ps();
        __m256 acc1 = _mm256_setzero_ps();
        for (; d + 16 <= dim; d += 16) {
            __m128i h0 = _mm_loadu_si128((const __m128i *)(v + d));
            __m128i h1 = _mm_loadu_si128((const __m128i *)(v + d + 8));
            __m256  f0 = _mm256_cvtph_ps(h0);
            __m256  f1 = _mm256_cvtph_ps(h1);
            __m256  q0 = _mm256_loadu_ps(q + d);
            __m256  q1 = _mm256_loadu_ps(q + d + 8);
            acc0 = _mm256_fmadd_ps(f0, q0, acc0);
            acc1 = _mm256_fmadd_ps(f1, q1, acc1);
        }
        __m256 acc = _mm256_add_ps(acc0, acc1);
        __m128 lo128 = _mm256_castps256_ps128(acc);
        __m128 hi128 = _mm256_extractf128_ps(acc, 1);
        __m128 s128  = _mm_add_ps(lo128, hi128);
        s128 = _mm_hadd_ps(s128, s128);
        s128 = _mm_hadd_ps(s128, s128);
        sum = _mm_cvtss_f32(s128);
#endif
        for (; d < dim; ++d) {
            sum += f16_to_f32_scalar(v[d]) * q[d];
        }
        out_scores[i] = sum;
    }
}
