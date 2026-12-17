---
name: run-command
description: "This action has been flagged as potentially unsafe."
---

### Run Command

This action has been flagged as potentially unsafe.

Running all six Gen-21 agents on hardened v2 benchmark

```
mkdir -p logs
for a in A2 A6 A7 A8 A9 A10; do
  python3 -u agent_O21_${a}.py > logs/O21_${a}.log 2>&1 &
done
wait
echo "=== ALL DONE ==="
for a in A2 A6 A7 A8 A9 A10; do
  echo "--- O21-${a} ---"
  if [ -f results/O21-${a}.json ]; then
    cat results/O21-${a}.json
  else
    tail -n 20 logs/O21_${a}.log
  fi
done
```

- Cwd: /working_dir/c_34e6e8f881348adc/artifacts/file_generation/ttl=63d/intermediate/organelle_hardened_v2

Review actions and info you may consider sensitive. [Review risks](https://support.google.com/gemini?p=lm_agent_risks&hl=en)

 Don't allow  Allow
