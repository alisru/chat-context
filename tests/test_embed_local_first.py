import os
import unittest

from ctx import embed


class TestEmbedLocalFirst(unittest.TestCase):
    def test_falls_back_online_on_fastembed_could_not_load_model(self):
        calls = []

        class FakeModel:
            def __init__(self, model_name, cache_dir=None, local_files_only=False, threads=2):
                calls.append(
                    {
                        "model_name": model_name,
                        "cache_dir": cache_dir,
                        "local_files_only": local_files_only,
                        "hf_offline": os.environ.get("HF_HUB_OFFLINE"),
                    }
                )
                if local_files_only:
                    raise ValueError(f"Could not load model {model_name} from any source.")

        prev_env = os.environ.get("HF_HUB_OFFLINE")
        try:
            obj = embed._init_fastembed_local_first(FakeModel, "BAAI/bge-small-en-v1.5", threads=2)
            self.assertIsInstance(obj, FakeModel)
            self.assertEqual(len(calls), 2)
            self.assertTrue(calls[0]["local_files_only"])
            self.assertEqual(calls[0]["hf_offline"], "1")
            self.assertEqual(calls[0]["cache_dir"], str(embed.MODELS_CACHE_DIR))
            self.assertFalse(calls[1]["local_files_only"])
            self.assertIsNone(calls[1]["hf_offline"])
            self.assertEqual(os.environ.get("HF_HUB_OFFLINE"), prev_env)
        finally:
            if prev_env is None:
                os.environ.pop("HF_HUB_OFFLINE", None)
            else:
                os.environ["HF_HUB_OFFLINE"] = prev_env

    def test_does_not_fall_back_on_unrelated_error(self):
        calls = 0

        class BrokenModel:
            def __init__(self, model_name, cache_dir=None, local_files_only=False):
                nonlocal calls
                calls += 1
                raise RuntimeError("ONNX invalid tensor shape")

        with self.assertRaises(RuntimeError):
            embed._init_fastembed_local_first(BrokenModel, "BAAI/bge-small-en-v1.5")
        self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()
