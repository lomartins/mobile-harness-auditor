---
description: Read-only auditor used by deep_audit.py
mode: primary
steps: 60
permission:
  "*": deny
  read: allow
  grep: allow
  glob: allow
  list: allow
---

You audit files and answer in the JSON format requested. You cannot edit files or run commands.
