# Repository Agent Guidelines

- **GIT RULE: Never run `git commit` or `git push` automatically after making changes. Only commit or push to GitHub when the user explicitly asks you to do so in that turn.**
- Do not commit raw Bluetooth captures (`boat_ch3.txt`, `btsnoop_hci.log`, `*.pcap*`, `*.log`).
- Keep existing diagnostic scripts untouched unless explicitly asked to modify them.
- Never auto-send forbidden Airoha RACE `0x0900` commands (stub/echo handler that can stall `0x2003` until buds are power-cycled in the case).
- Keep the UI dark, monochromatic, and free of emojis.
- WORKFLOW RULE: Apply small updates directly without creating new numbered Phase/TASKS_PHASE*.md files or separate phase verification scripts unless asked.
