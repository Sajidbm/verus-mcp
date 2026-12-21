"""Exercise the project tool through the stdio MCP interface."""

import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = Path(__file__).resolve().parents[1] / "scripts" / "vx_mcp.py"
TEST_VERUS = os.environ.get("VX_TEST_VERUS")


class ProjectVerificationTest(unittest.IsolatedAsyncioTestCase):
    async def test_project_tool_requires_configured_root(self):
        env = dict(os.environ)
        env.pop("VX_PROJECT_ROOT", None)
        server = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=env)
        async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            names = {tool.name for tool in (await session.list_tools()).tools}
            self.assertIn("verify", names)
            self.assertIn("check", names)
            self.assertNotIn("verify_project", names)

    @unittest.skipUnless(TEST_VERUS, "set VX_TEST_VERUS to an unpacked Verus release")
    async def test_two_crate_workspace(self):
        verus = Path(TEST_VERUS).resolve()
        version = json.loads((verus / "version.json").read_text())["verus"]["version"]
        with TemporaryDirectory() as folder:
            root = Path(folder) / "projects"
            project = root / "workspace with spaces"
            for name in ("lemmas", "client"):
                (project / name / "src").mkdir(parents=True)
                (project / name / "Cargo.toml").write_text(
                    f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n'
                    f'[dependencies]\nvstd = {{ path = {json.dumps(str(verus / "vstd"))} }}\n'
                    '[package.metadata.verus]\nverify = true\n'
                )
            (project / "Cargo.toml").write_text(
                '[workspace]\nmembers = ["lemmas", "client"]\nresolver = "2"\n'
            )
            with (project / "client" / "Cargo.toml").open("a") as manifest:
                manifest.write('[dependencies.lemmas]\npath = "../lemmas"\n'
                               '[features]\nfailing-proof = []\n')
            (project / "lemmas" / "src" / "lib.rs").write_text(
                "use vstd::prelude::*;\n"
                "verus! {\npub proof fn arithmetic() ensures 1 + 1 == 2 {}\n}\n"
            )
            (project / "client" / "src" / "lib.rs").write_text(
                "use vstd::prelude::*;\n"
                "verus! {\nproof fn client() {\n"
                '    lemmas::arithmetic();\n    #[cfg(feature = "failing-proof")]\n'
                "    assert(1 + 1 == 3);\n}\n}\n"
            )
            outside = Path(folder) / "Cargo.toml"
            outside.write_text("[workspace]\n")
            (root / "Cargo.toml").symlink_to(outside)
            env = {**os.environ, "VX_PROJECT_ROOT": str(root),
                   "PATH": os.pathsep.join((str(verus), os.environ["PATH"]))}
            server = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=env)
            async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                rejected = await session.call_tool("verify_project")
                self.assertTrue(rejected.is_error, rejected)
                self.assertIn("manifest must be inside VX_PROJECT_ROOT", rejected.content[0].text)

                verified = await session.call_tool("verify_project", {
                    "manifest_path": "workspace with spaces/Cargo.toml",
                    "workspace": True,
                })
                self.assertFalse(verified.is_error, verified)
                passed = verified.structured_content
                self.assertEqual(passed["exit_code"], 0, passed)
                self.assertEqual(passed["verus_version"], version, passed)
                self.assertEqual(passed["scope"], "verify")
                self.assertIn("verification results::", passed["output"])

                failed = await session.call_tool("verify_project", {
                    "manifest_path": "workspace with spaces/client/Cargo.toml",
                    "packages": ["client"],
                    "features": ["failing-proof"],
                    "mode": "focus",
                    "expand_errors": True,
                })
                self.assertFalse(failed.is_error, failed)
                result = failed.structured_content
                self.assertNotEqual(result["exit_code"], 0, result)
                self.assertEqual(result["scope"], "focus")
                self.assertFalse(result["timed_out"], result)
                failure = next((d for d in result["diagnostics"]
                                if d["message"] == "assertion failed"), None)
                self.assertIsNotNone(failure, result)
                self.assertEqual(failure["file"], "workspace with spaces/client/src/lib.rs")
                self.assertEqual(failure["line"], 6)
                self.assertTrue(any(s["primary"] and s["line"] == 6 and s["column"] > 0
                                    for s in failure["spans"]), failure)


if __name__ == "__main__":
    unittest.main()
