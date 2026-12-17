import os, re, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class Hygiene(unittest.TestCase):
    def run_script(self, *args):
        # UTF-8, not the Windows console code page: a non-decodable byte must not kill the pipe reader.
        return subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")

    def test_permissions_doc_matches_the_code(self):
        r = self.run_script("scripts/gen_docs.py", "--check"); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_no_junk_folders_from_shell_brace_expansion(self):
        r = self.run_script("scripts/scaffold_check.py"); self.assertEqual(r.returncode, 0, r.stdout)

    def test_no_secret_shaped_text_anywhere_in_the_project(self):
        from igris.doctor import scan_plaintext_secrets
        # tests/ is skipped by the scanner (fixtures contain fake keys on purpose); everything else must be clean
        self.assertEqual(scan_plaintext_secrets([ROOT]), [])

    def test_no_dangerous_dom_sinks_in_any_ui_module(self):
        ui = ROOT / "src/igris/ui"; mods = sorted(ui.glob("*.js")); self.assertGreaterEqual(len(mods), 10)
        for f in mods:
            js = f.read_text(encoding="utf-8")
            for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "setAttribute('style'", "localStorage", "XMLHttpRequest"):
                self.assertNotIn(bad, js, f"{f.name}: {bad}")
            self.assertNotRegex(js, r"""(?:from\s+|import\s*\(\s*)['"]https?:""", f.name)            # no module may be loaded from the internet
            self.assertNotRegex(js, r"""fetch\(\s*['"`]https?:""", f.name)                          # every request is same-origin
        html = (ui / "index.html").read_text(encoding="utf-8")
        self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)"); self.assertNotIn("style=", html); self.assertNotIn("http://", html.replace("http://www.w3.org", ""))
        css = (ui / "style.css").read_text(encoding="utf-8")
        self.assertNotRegex(css, r"url\(\s*['\"]?https?:"); self.assertNotIn("@import", css)

    def test_ui_modules_are_syntactically_valid_javascript(self):
        import shutil
        if not shutil.which("node"): self.skipTest("node not installed")
        for f in sorted((ROOT / "src/igris/ui").glob("*.js")):
            # Bytes in, bytes out. On Windows + Python 3.13, text=True encodes stdin with
            # the console code page; a character it cannot encode kills the writer thread
            # and communicate() then waits forever.
            r = subprocess.run(["node", "--input-type=module", "--check"], input=f.read_bytes(), capture_output=True)
            self.assertEqual(r.returncode, 0, f"{f.name}: {r.stderr.decode('utf-8', 'replace')}")

    def test_python_sources_have_no_leftover_markers_or_debug_prints(self):
        for p in (ROOT / "src").rglob("*.py"):
            text = p.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(?m)^\s*(print\(|breakpoint\(|import pdb)(?!.*# ok)" if p.name not in ("cli.py",) else r"(?m)^\s*(breakpoint\(|import pdb)", str(p))
            self.assertNotRegex(text, r"\b(TODO|FIXME|XXX)\b", str(p))

    def test_hotkey_module_is_inert_off_windows(self):
        from igris.hotkey import PanicHotkey
        h = PanicHotkey(lambda: None)
        if os.name != "nt": self.assertFalse(h.supported); self.assertFalse(h.start()); self.assertIn("Windows", h.error)
        h.stop()


if __name__ == "__main__":
    unittest.main()
