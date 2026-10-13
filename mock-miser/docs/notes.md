# Quick command reference

See README.md for the full guide. All commands assume the repo root and an active venv.

```bash
# Start Mock Core (web UI + audit-log writer)
./start-core.sh              # or: cd core && python -m uvicorn main:app --reload

# Start the datastream (audit log -> JSON events)
./start-stream.sh            # or: cd datastream && python main.py

# Generate activity
cd core && python -m app.synthetic.generator --mode realistic --iterations 50 --seed 7

# Run tests
cd core && python -m pytest
cd .. && python -m pytest datastream/tests

# Clear all generated data (files, events, cursor, published-ids log)
./reset.sh
```