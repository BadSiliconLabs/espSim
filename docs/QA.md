# Software QA (2026-11-23): espSim and espOS

What was checked beyond the test suite, what was found, and what was fixed. The hardware review of the carrier boards
is in `examples/espos/hardware/QA.md`.

## How

| Check | Scope |
|---|---|
| Test suite | 85 tests, then 3 new regression tests for the findings below |
| Lint | pyflakes on `espsim/`, `tests/`, the espOS board and asset tools |
| espOS compile | `--warnings all` (the normal build hides them) |
| espOS shell, live | about 200 commands over serial and the keyboard: normal use, missing files, bad arguments, empty pipes, quoting, globs, variables, scripts, every full-screen app opened and left with ESC |
| espOS memory | free heap sampled through 400 commands and 5 minutes idle |
| espSim GUI | every menu and toolbar action triggered with espOS running (dialogs answered at once), none may raise |
| MCP server | spoken to over stdio as Claude Code does: 74 tools listed, a build-and-run cycle, bad input, paths outside the project |
| MCP to app channel | a running app found through its endpoint file, calls forwarded, file permissions |
| Examples | kitchen_sink, motion and sensors built and run 15 s each, displays looked at |
| Packaging | the release archive unpacked fresh and run under a terminal, as on the user's machine |
| Python 3.14 | the code searched for APIs 3.14 changed or removed; every module imported with deprecation warnings as errors (on 3.13) |

## Found and fixed

### espSim
| Finding | Effect | Fix |
|---|---|---|
| `start.sh` never rebuilt the engine after setup | engine changes in later packages (CardKB chip, companion RESET/BOOT) never reached an installed machine | every start runs an incremental engine build (about a second when nothing changed) and syncs `requirements.txt` |
| Engines outlive a crashed espSim or MCP session | three orphaned engines found on the dev machine, running for days at ~60 % of a core together | `--exit-with-parent` in the engine (stops within a second); espSim passes it when the engine supports it. First version failed: `eprintln!` panics on the dead pipe and killed the watcher thread |
| `set_input` accepted GPIO 999, -1, level 2 | an agent was told it worked while nothing happened | checked against the board's GPIOs; level 0 or 1 |
| Sketch save, agent `write_file` and the saved flash were overwritten in place | a crash or full disk mid-write leaves a truncated file | written to a temporary file, flushed, renamed over (`paths.atomic_write`) |
| UART1/UART2 traffic signalled to the GUI one event at a time | needless GUI load with a LoRa companion or GPS | filtered like the other high-rate traffic |
| MCP server version empty | `/mcp` shows no version | the package version |
| App endpoint file (token) created readable, then restricted | a moment where other local users could read the token | created with mode 600 |
| The sensors example's display stays black until touched | looks broken | "touch to draw" hint |
| README did not say how to update | | update notes |

(Fixed earlier the same day, from the user's reports: SD sync hanging on a terminal, port 8088 busy, the radio's
UART1 bytes in the console, display pixels uneven at fractional zoom, parts covering the espOS display.)

### espOS
| Finding | Fix |
|---|---|
| `tee -a FILE` overwrote instead of appending (the option parser removed `-a` before tee looked for it) | `-a` read first |
| `set NAME=value` did nothing (only `NAME=value` worked) | both work |
| `mkdir` of an existing folder said "created" | "already exists" |
| `rm` / `rmdir` said only "failed" | the reason: no such file, is a folder, is a file, not empty |
| `cat` with no file said ": cannot read" | usage line |
| Commands typed on the serial console were not in `history` and did not count as activity (the screen saver started while in use) | both |
| `find /sd .gif` found nothing (patterns had to be wildcards) | plain text matches anywhere in the name |
| `alarm 99:99` was accepted; `alarm 7:30` was refused | times checked (00:00 to 23:59), `7:30` becomes `07:30` |
| `run`, `upload`, `get`, `install` with no argument printed `: no such app`, `: cannot write`, `not connected` | usage lines |
| 3 printf format warnings, 1 wrong Lua table size hint | fixed |

## Checked and fine

- No crash, reset or watchdog in any of the ~200 commands or the 400-command soak.
- **Memory:** no leak. Free heap falls while the 300-line console scrollback fills (about 55 bytes a command), then
  flattens; the remaining slow fall (about 100 bytes per 30 s idle) is mesh messages, capped at 200. Wi-Fi takes
  44 KB once on first use, the BLE stack 42 KB, both by design.
- Project zip import refuses `..` and absolute paths; the MCP server refuses paths outside the project.
- The app's control channel listens on 127.0.0.1 only and needs the random token.
- GUI: 60 actions with a simulation running, no exception (the plotting library's "Export..." needs a right-click
  first; not reachable otherwise).
- Every example builds and runs; the help screen's promises (globs, `${NAME}`, quoting, `>>`, `grep -r`, scripts
  with `$1`, `export`) all work.

## Open

- Python 3.14 itself was not run here (not installed); the code was checked for 3.14 changes only.
- espOS keeps up to 200 mesh messages in internal RAM (~30 KB at most); PSRAM would leave more for apps.
