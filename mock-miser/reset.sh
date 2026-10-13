#!/usr/bin/env bash
# reset.sh — wipe all generated data and return the project to a clean first-run state.
# Safe to run while the services are stopped; stop them first if they are running.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="$SCRIPT_DIR/core/data"

echo "Resetting mock-miser data..."

# DMSII output files (member, account, loan, transaction, audit logs)
rm -f "$DATA_DIR"/output/MISER_*
echo "  cleared output files"

# Datastream cursor (resume position in audit log)
rm -f "$DATA_DIR/datastream_cursor.json"
echo "  cleared datastream cursor"

# CDC event log
rm -f "$DATA_DIR/events.jsonl"
echo "  cleared event log"

# Published event ids (dedupe log). Event ids restart from the beginning after a
# reset, so a stale log would make the datastream skip every new event.
rm -f "$DATA_DIR/datastream_published.log"
echo "  cleared published-ids log"

# Events that could not be decoded
rm -f "$DATA_DIR/events_quarantine.jsonl"
echo "  cleared quarantine log"

echo "Done. Start core and datastream fresh to begin."
