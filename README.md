# RepoPilot

RepoPilot turns a GitHub URL into a visible, reviewable installation plan. It
uses only the Python standard library and never runs commands through a shell.

## Install

From this directory:

```bash
python -m venv .venv
.venv/bin/pip install -e .       # Windows: .venv\Scripts\pip install -e .
```

Or run it without installing:

```bash
python -m repopilot --help
```

## Examples

```bash
repopilot analyze https://github.com/user/project
repopilot install https://github.com/user/project --dry-run
repopilot install https://github.com/user/project
repopilot doctor
repopilot list
repopilot logs user-project
```

`--yes` skips the normal preview confirmation, but blocked commands and
destructive replacement of an existing project still require explicit action.
Repository code is treated as untrusted: shell scripts, `make`, Docker, and
package lifecycle installs are shown as review-risk operations.

The default workspace is `~/.repopilot`:

```text
repositories/   cloned projects
logs/           one JSON log per installation
```

This MVP supports detection and installation planning for Node.js, Python,
Rust, Go, Maven/Gradle, Docker, Make, C/C++, Ruby, PHP, and .NET. Unknown
repositories are reported without executing anything.

## Development

```bash
python -m unittest discover -s tests -v
```
