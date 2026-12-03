# vx MCP for Verus

`vx` is a local toolkit for working on Verus proofs. The MCP server lets a
client read and edit exercises, verify proofs, check edits against a frozen
exercise, and search the Verus guide, standard library, and examples.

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
