# vx MCP for Verus

`vx` is a local toolkit for working on Verus proofs. The MCP server lets a
client verify Cargo projects, read and edit exercises, check edits against a
frozen exercise, and search the Verus guide, standard library, and examples.

## Start the server

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). From the
checkout, fetch the server's dependencies once while online.

```sh
uv sync --script scripts/vx_mcp.py
```

Configure your MCP client to launch the server over stdio.

```sh
uv run --offline --script /absolute/path/to/checkout/scripts/vx_mcp.py
```

For example, in Claude Code run this from the checkout.

```sh
claude mcp add vx -- uv run --offline --script "$PWD/scripts/vx_mcp.py"
```

## Verify a Cargo project

Set `VX_PROJECT_ROOT` in the MCP server's environment to enable `verify_project`.
Put the project's Cargo and Verus toolchain on the server's `PATH`. The same
`cargo verus verify` command should work from the project directory in a shell.
The crates to verify must opt in with `[package.metadata.verus]` and
`verify = true`, as described in the [Verus Cargo guide](https://verus-lang.github.io/verus/guide/cargo_verus.html).

```sh
VX_PROJECT_ROOT=/absolute/path/to/project \
  uv run --offline --script /absolute/path/to/vx/scripts/vx_mcp.py
```

Call `verify_project` with no arguments to use the root `Cargo.toml`. For a
project nested under the configured root, specify its manifest. For example,
the following tool arguments verify the `client` package with feature
`fast-path` enabled.

```json
{
  "manifest_path": "crates/Cargo.toml",
  "packages": ["client"],
  "features": ["fast-path"],
  "expand_errors": true
}
```

Use `workspace: true` to select all workspace members. For iteration,
`mode: "focus"` skips re-verifying dependencies and reports that scope in
the result. The default mode verifies dependencies as well. The result
includes the command, verifier version when available, exit code, and
compiler diagnostics with source spans. Paths inside the configured root
are relative to that root.

Cargo uses the project's configuration and normal build cache. It can
execute project build scripts and fetch dependencies. Set `offline: true`
with a warm cache or vendored dependencies and `locked: true` to require an
up-to-date lockfile. The `uv --offline` flag only applies to the MCP server's
Python dependencies. For matching offline docs, point `tools/verus/` at the
same Verus release that the project uses and sync the documentation below.

## Verify your own exercises

Follow the [Verus installation instructions](https://github.com/verus-lang/verus/blob/main/INSTALL.md)
for your platform and put the unpacked release in `tools/verus/`, so the
verifier is at `tools/verus/verus`. Put an exercise at
`problems/my-exercise/exercise.rs`. Run `list_exercises` or `read_exercise`
from your MCP client, then use `verify` to check it.

To use `check`, `diff`, and `reset`, register a pristine copy before making
edits. The `vx` command-line tool runs with Python 3.10 or newer.

```sh
python3 scripts/vx freeze problems/my-exercise/exercise.rs
```

See the [exercise guidelines](problems/guidelines.md) for the proof-editing
workflow.

## Set up offline Verus documentation

For `guide` and `examples`, get the Verus source and build a snapshot at the
commit recorded by your installed release. `vstd` reads the sources shipped
with the release.

```sh
git clone --no-checkout https://github.com/verus-lang/verus.git tools/verus-guide
python3 scripts/vx docs sync
```

Exercises configured to allow edits to function `decreases` clauses also
require the optional syntax parser. Build it and set `VX_PARSER` in the
MCP client's environment.

```sh
cargo build --locked --release --manifest-path scripts/vx-parser/Cargo.toml
export VX_PARSER="$PWD/scripts/vx-parser/target/release/vx-parser"
```

## Test project verification

The stdio integration test creates a two-crate workspace and checks both a
successful run and the source location of a failing proof. Set
`VX_TEST_VERUS` to an unpacked Verus release that provides `cargo-verus`.

```sh
VX_TEST_VERUS="$PWD/tools/verus" uv run --with 'fastmcp>=4.2,<5' \
  python -m unittest discover -s tests
```

## Use vx from another checkout

By default vx looks for `problems/` and `tools/` next to its own `scripts/`
directory. To keep vx in a submodule or a separate clone, set `VX_ROOT` to the
checkout that holds `problems/` and `tools/`.

```sh
VX_ROOT=/path/to/project python /path/to/verus-mcp/scripts/vx verify problems/x/exercise.rs
```
