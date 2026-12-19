# Resolve an uncertain OpenAI charge

Use this procedure from the host shell with access to the private Aurora workspace. In WordPress, pause research and wait for active work to drain. In Provider settings use the interrupted-request recovery action if the worker stopped before finalizing the request. That action records unresolved dispatches as held. Keep the plugin and installed backend matched, and take a private backup before adjudicating unresolved usage.

Use the selected backend path shown in Maintenance. Set `AURORA_RELEASE` to that private release directory and `AURORA_PROVIDER` to the workspace's `data/provider` directory. Run as the account that owns the private files. The audit actor is the numeric WordPress administrator ID of the person responsible for the decision. The checked launcher verifies the selected CPython dependency files before loading recovery. If it reports `dependencies_mismatch`, restore the matched private backend before attempting adjudication.

```sh
"$AURORA_RELEASE/venv/bin/python" -I -S -B "$AURORA_RELEASE/knowledge/backend_python.py" \
  entry usage-recovery "$AURORA_PROVIDER" --actor "$AURORA_ADMIN_ID" list
```

Locate the operation and stage in `held`. Stage ordinals start at zero. A retained direct answer uses stage `-1`. Keep provider receipts and supporting evidence private. Use the following syntax for a charge confirmed by a provider receipt and measured usage.

```sh
"$AURORA_RELEASE/venv/bin/python" -I -S -B "$AURORA_RELEASE/knowledge/backend_python.py" \
  entry usage-recovery "$AURORA_PROVIDER" --actor "$AURORA_ADMIN_ID" resolve \
  "$AURORA_OPERATION" "$AURORA_STAGE" confirmed --reference "$AURORA_EVIDENCE_ID" \
  --receipt "$AURORA_RECEIPT" --input-tokens "$AURORA_INPUT" --output-tokens "$AURORA_OUTPUT"
```

Use `estimated` with a documented reason to settle the full held reservation when the provider contract permits estimation. Use `no-charge` with evidence that the provider did not charge. Omit the receipt and token flags for either decision. The application rejects a second decision for the same stage. If a command is interrupted, run `list` again and check `decisions` before retrying.

The command holds the existing provider lock. If the owner is busy, let it finish. If it reports `recovery_required`, run the WordPress interrupted-request recovery action before trying again. A completed decision keeps the site paused, preserves independent accounting faults, and leaves other uncertain stages held. Review the ledger and research readiness in WordPress before explicitly enabling research again.
