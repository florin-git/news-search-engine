# Experiment: live RSS check at query time

Question: when the index is stale, how much does polling the feeds at query time recover, and what does it cost? Results and conclusions are in DESIGN.md, section 11.

1. Cost and feed windows (real network, about 70 requests per run):
   ```bash
   uv run python experiments/live_rss/measure_poll.py --workers 16                  # full feeds: windows
   uv run python experiments/live_rss/measure_poll.py --workers 70 --conditional    # response times
   ```
2. Quality (offline replay on a snapshot, about 5 min on CPU):
   ```bash
   uv run python experiments/live_rss/replay.py --db data/snapshots/X.db \
       --windows data/experiments/live_poll-A.json --timings data/experiments/live_poll-B-conditional.json
   ```

Outputs go to `data/experiments/` (not committed).
