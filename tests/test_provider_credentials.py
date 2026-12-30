"""Offline regression checks using the actual Legible provider-selection functions.

No model calls are made. Subprocesses receive only fresh synthetic credentials,
not the invoking shell's API keys. The probe replaces the entry point in a
temporary copy of coder.lbl; the startup tests also run the normal entry point.
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "coder.lbl"
QWEN = "https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
DASHSCOPE = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
LOCAL = "http://127.0.0.1:1234/v1"
FALLBACK = "http://localhost:1234/v1"
DUMMY = {
    "OPENAI_API_KEY": "synthetic-openai",
    "DASHSCOPE_API_KEY": "synthetic-dashscope",
    "ALIBABA_TOKEN_PLAN_API_KEY": "synthetic-token-plan",
    "GEMINI_API_KEY": "synthetic-gemini",
    "LEGIBLE_CODER_API_KEY": "synthetic-explicit",
}
LEGIBLE = os.environ.get("LEGIBLE_BIN") or shutil.which("legible")
PROBE = """function main(): nothing
  intent: inspect provider mappings from synthetic environment credentials without sending requests
  let providers: a list of a mapping from text to text = build_provider_list()
  for prov in providers do
    print(get(prov, "name") ++ "|" ++ get(prov, "url") ++ "|" ++ get(prov, "key"))
  end
end
"""


def clean_env(values):
    # Only environment variables needed by the OS/interpreter; no credentials.
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "LD_LIBRARY_PATH",
                                      "DYLD_LIBRARY_PATH", "LANG", "LC_ALL") if k in os.environ}
    return {**env, **values}


class SourcePolicyTests(unittest.TestCase):
    def test_no_openai_alias_in_runtime(self):
        self.assertNotIn("OPENAI_API_KEY", SOURCE.read_text(encoding="utf-8"))


class ProviderSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not LEGIBLE:
            raise RuntimeError("Legible interpreter required for runtime checks")
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.probe = Path(cls.directory.name) / "provider_probe.lbl"
        for module in ("turn_budget.lbl", "kv_cache.lbl"):
            shutil.copy(ROOT / module, cls.directory.name)
        source = SOURCE.read_text(encoding="utf-8")
        # All functions, including provider selection, are unchanged.
        prefix, marker, _main = source.rpartition("function main(): nothing")
        if not marker:
            raise AssertionError("Cannot locate the CLI entry point")
        cls.probe.write_text(prefix + PROBE, encoding="utf-8")

    def invoke(self, script, values, stdin=""):
        return subprocess.run([LEGIBLE, "run", str(script)], cwd=ROOT,
                              env=clean_env(values), input=stdin, text=True,
                              encoding="utf-8", capture_output=True, timeout=30)

    def providers(self, values):
        result = self.invoke(self.probe, values)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return [tuple(line.strip().split("|")) for line in result.stdout.splitlines()
                if "|" in line]

    def test_no_keys_uses_local_fallback(self):
        self.assertEqual(self.providers({}), [("LM Studio", FALLBACK, "lm-studio")])

    def test_generic_openai_key_does_not_enable_qwen(self):
        self.assertEqual(self.providers({"OPENAI_API_KEY": DUMMY["OPENAI_API_KEY"]}),
                         [("LM Studio", FALLBACK, "lm-studio")])

    def test_generic_openai_key_does_not_supersede_gemini(self):
        self.assertEqual(self.providers({k: DUMMY[k] for k in ("OPENAI_API_KEY", "GEMINI_API_KEY")}),
                         [("Gemini", "https://generativelanguage.googleapis.com/v1beta/openai",
                           DUMMY["GEMINI_API_KEY"]), ("LM Studio", FALLBACK, "lm-studio")])

    def test_dashscope_key_enables_qwen(self):
        self.assertEqual(self.providers({"DASHSCOPE_API_KEY": DUMMY["DASHSCOPE_API_KEY"]}),
                         [("Qwen", QWEN, DUMMY["DASHSCOPE_API_KEY"]),
                          ("LM Studio", FALLBACK, "lm-studio")])

    def test_token_plan_key_enables_qwen(self):
        self.assertEqual(self.providers({k: DUMMY[k] for k in ("OPENAI_API_KEY", "ALIBABA_TOKEN_PLAN_API_KEY")}),
                         [("Qwen", QWEN, DUMMY["ALIBABA_TOKEN_PLAN_API_KEY"]),
                          ("LM Studio", FALLBACK, "lm-studio")])

    def test_dashscope_precedes_token_plan(self):
        self.assertEqual(self.providers({k: DUMMY[k] for k in
                                         ("OPENAI_API_KEY", "DASHSCOPE_API_KEY", "ALIBABA_TOKEN_PLAN_API_KEY")}),
                         [("Qwen", QWEN, DUMMY["DASHSCOPE_API_KEY"]),
                          ("LM Studio", FALLBACK, "lm-studio")])

    def test_explicit_qwen_rejects_generic_openai_key(self):
        for endpoint in (QWEN, DASHSCOPE):
            with self.subTest(endpoint=endpoint):
                result = self.invoke(self.probe, {"LEGIBLE_CODER_BASE_URL": endpoint,
                                                 "OPENAI_API_KEY": DUMMY["OPENAI_API_KEY"]})
                self.assertNotEqual(result.returncode, 0)
                output = result.stdout + result.stderr
                self.assertIn("no Qwen API key is set", output)
                self.assertNotIn(DUMMY["OPENAI_API_KEY"], output)

    def test_explicit_qwen_keeps_provider_key(self):
        for endpoint in (QWEN, DASHSCOPE):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.providers({"LEGIBLE_CODER_BASE_URL": endpoint,
                                                 "DASHSCOPE_API_KEY": DUMMY["DASHSCOPE_API_KEY"]}),
                                 [("Custom", endpoint, DUMMY["DASHSCOPE_API_KEY"])])

    def test_explicit_key_override_remains_supported(self):
        self.assertEqual(self.providers({"LEGIBLE_CODER_BASE_URL": QWEN, **DUMMY}),
                         [("Custom", QWEN, DUMMY["LEGIBLE_CODER_API_KEY"])])

    def test_explicit_local_excludes_cloud_fallbacks(self):
        cloud_keys = {k: v for k, v in DUMMY.items() if k != "LEGIBLE_CODER_API_KEY"}
        self.assertEqual(self.providers({"LEGIBLE_CODER_BASE_URL": LOCAL, **cloud_keys}),
                         [("Custom", LOCAL, "lm-studio")])

    def test_cli_startup_with_only_generic_key(self):
        result = self.invoke(SOURCE, {"OPENAI_API_KEY": DUMMY["OPENAI_API_KEY"]}, "quit\n")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("via LM Studio", result.stdout)
        self.assertNotIn("Fallbacks:", result.stdout)
        self.assertIn("Goodbye!", result.stdout)

    def test_cli_startup_with_dashscope_key(self):
        result = self.invoke(SOURCE, {"DASHSCOPE_API_KEY": DUMMY["DASHSCOPE_API_KEY"]}, "quit\n")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("via Qwen", result.stdout)
        self.assertIn("Goodbye!", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
