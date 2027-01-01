"""檔案用途：驗證單獨取用與真實缺檔／越界失敗。所在層：套件測試。主要關聯：scripts/check.py。"""
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bundle_check", ROOT / "scripts/check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class BundleTests(unittest.TestCase):
    def copy_skill(self, directory, name="awm-onboarding"):
        destination = Path(directory) / "skills" / name
        shutil.copytree(ROOT / "skills" / name, destination)
        return destination

    def run_skill(self, value, *options):
        return subprocess.run([sys.executable, str(ROOT / "scripts/check.py"), "--skill", str(value), *options],
                              capture_output=True, text=True)

    def test_skill_name_and_copied_directory(self):
        self.assertEqual(self.run_skill("awm-onboarding").returncode, 0)
        with tempfile.TemporaryDirectory() as directory:
            skill = self.copy_skill(directory)
            self.assertEqual(self.run_skill(skill).returncode, 0)
            (skill / ".env").write_text("synthetic")
            result = self.run_skill(skill, "--json")
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)["errors"], [{"path": "awm-onboarding/.env", "category": "protected-file"}])
            self.assertNotIn(directory, result.stdout)

    def test_skill_rejects_traversal_and_symlinks(self):
        self.assertIn("invalid-path", self.run_skill("../skills/awm-onboarding").stderr)
        with tempfile.TemporaryDirectory() as directory:
            skill = self.copy_skill(directory)
            link = Path(directory) / skill.name
            link.symlink_to(skill, target_is_directory=True)
            self.assertIn("symlink", self.run_skill(link).stderr)
            (skill / "linked").symlink_to(skill / "LICENSE")
            self.assertIn("symlink", self.run_skill(skill).stderr)

    def test_collection(self):
        self.assertEqual(check.validate_repository(ROOT), [])

    def test_individual_skills_survive_unrelated_project_layouts(self):
        # 只複製一個 skill；不帶根文件、其他 skill 或來源產品，才會抓到隱藏相依。
        for project, instruction, commands in [
            ("python-cli", "Use the existing Python CLI and preserve input files.", "check:\n\tpython3 -m unittest\n"),
            ("static-site", "Use browser checks and the existing styles.", "check:\n\t./verify-site\n"),
            ("rust-tool", "Keep the existing stable branch workflow.", "check:\n\tcargo test\n"),
        ]:
            for source in (ROOT / "skills").iterdir():
                with self.subTest(project=project, skill=source.name), tempfile.TemporaryDirectory() as directory:
                    parent = Path(directory) / project
                    parent.mkdir()
                    policy = parent / "PROJECT_RULES.md"
                    policy.write_text(instruction)
                    (parent / "Makefile").write_text(commands)
                    skill = self.copy_skill(parent, source.name)
                    self.assertEqual(check.validate_skill(skill), [])
                    self.assertEqual(policy.read_text(), instruction)
                    self.assertEqual((parent / "Makefile").read_text(), commands)

    def test_missing_reference_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            skill = self.copy_skill(directory)
            (skill / "references/guide.md").unlink()
            self.assertTrue(any("missing-reference" in error for error in check.validate_skill(skill)))

    def test_escape_is_rejected_even_when_target_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            skill = self.copy_skill(directory)
            (skill.parent / "outside.md").write_text("synthetic unrelated document")
            with (skill / "SKILL.md").open("a") as stream:
                stream.write("\n[hidden dependency](../outside.md)\n")
            self.assertTrue(any("escaped-reference" in error for error in check.validate_skill(skill)))

    def test_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            skill = self.copy_skill(directory)
            target = Path(directory) / "outside.txt"
            target.write_text("synthetic outside content")
            (skill / "linked.txt").symlink_to(target)
            self.assertTrue(any("symlink" in error for error in check.validate_skill(skill)))

    def test_product_dependency_is_rejected_in_instructions(self):
        with tempfile.TemporaryDirectory() as directory:
            skill = self.copy_skill(directory)
            with (skill / "references/guide.md").open("a") as stream:
                stream.write("\nRead " + "RECORD_" + "COMPARE.md before all changes.\n")
            self.assertTrue(any("product-dependency" in error for error in check.validate_skill(skill)))

    def test_linked_entry_is_rejected_before_any_content_read(self):
        with tempfile.TemporaryDirectory() as directory:
            skill = self.copy_skill(directory)
            target = Path(directory) / "outside.md"
            target.write_text("synthetic outside content")
            entry = skill / "SKILL.md"
            entry.unlink()
            entry.symlink_to(target)
            # read_text 一旦被呼叫就失敗，證明拒絕不只是讀完外部內容後才補報錯。
            with patch.object(Path, "read_text", side_effect=AssertionError("unexpected read")):
                self.assertTrue(any("symlink" in error for error in check.validate_skill(skill)))

    def test_invalid_metadata_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            skill = self.copy_skill(directory)
            entry = skill / "SKILL.md"
            entry.write_text(entry.read_text().replace('name: "awm-onboarding"', 'name: "different-name"'))
            self.assertTrue(any("invalid-frontmatter" in error for error in check.validate_skill(skill)))

    def make_bundle(self, root, name="sample"):
        skill = root / "skills" / name
        (skill / "references").mkdir(parents=True)
        (skill / "references/guide.md").write_text("Guide")
        (skill / "NOTICE.md").write_text("Notice")
        (skill / "SKILL.md").write_text(
            f'---\nname: "{name}"\ndescription: "Example"\nlicense: "MIT"\n---\n'
        )
        license_bytes = b"Synthetic license\n"
        (root / "LICENSE").write_bytes(license_bytes)
        (skill / "LICENSE").write_bytes(license_bytes)
        (root / "provenance.json").write_text(json.dumps({
            "skills": [name],
            "sourceLicenseSha256": hashlib.sha256(license_bytes).hexdigest(),
        }))
        return skill

    def test_frontmatter_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            skill = self.make_bundle(Path(directory))
            entry = skill / "SKILL.md"
            valid = entry.read_text()
            for field in ('name: "sample"', 'description: "Example"', 'license: "MIT"'):
                for change, replacement in [("missing", ""), ("duplicate", f"{field}\n{field}\n")]:
                    with self.subTest(field=field, change=change):
                        entry.write_text(valid.replace(field + "\n", replacement))
                        self.assertEqual(check.validate_skill(skill), ["sample: invalid-frontmatter"])
            for original, replacement, expected in [
                ("Example", "x" * 1024, []),
                ("Example", "x" * 1025, ["sample: invalid-frontmatter"]),
                ("MIT", "Apache-2.0", ["sample: invalid-frontmatter"]),
            ]:
                with self.subTest(original=original, length=len(replacement)):
                    entry.write_text(valid.replace(original, replacement))
                    self.assertEqual(check.validate_skill(skill), expected)

    def test_name_rules_with_matching_directory(self):
        for name in ["a" * 64, "a" * 65, "Upper", "two_words", "two--hyphens"]:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                skill = self.make_bundle(Path(directory), name)
                expected = [] if name == "a" * 64 else [f"{name}: invalid-frontmatter"]
                self.assertEqual(check.validate_skill(skill), expected)

    def test_skill_license_must_match_root_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill = self.make_bundle(root)
            self.assertEqual(check.validate_repository(root), [])
            (skill / "LICENSE").write_bytes(b"Synthetic license\r\n")
            self.assertEqual(check.validate_repository(root), ["sample: license-mismatch"])

    def test_root_document_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            self.make_bundle(root)
            (root.parent / "outside.md").write_text("Outside")
            for target, expected in [
                ("skills/sample/SKILL.md", []),
                ("missing.md", ["README.md: missing-reference"]),
                ("../outside.md", ["README.md: escaped-reference"]),
            ]:
                with self.subTest(target=target):
                    (root / "README.md").write_text(f"[Guide]({target})")
                    self.assertEqual(check.validate_repository(root), expected)

    def test_sensitive_patterns_are_not_reprinted(self):
        # 合成憑證只在記憶體拼接；錯誤訊息只回傳類別，不能再次散播命中內容。
        credential = "ghp_" + "x" * 36
        self.assertEqual(check.public_problems(Path("fixture.md"), credential), ["credential-pattern"])
        self.assertEqual(check.public_problems(Path(".env.local"), ""), ["protected-file"])
        self.assertEqual(check.public_problems(Path("guide.md"), "/Users/example/project"), [])

    def test_asset_png_allowlist(self):
        # 僅根目錄 assets/ 直接層級的小寫 .png 有效檔案可通過，子目錄、大寫副檔名與偽裝二進位檔皆應拒絕。
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            skill = self.make_bundle(root)
            (root / "assets").mkdir()
            (root / "assets/social-preview.png").write_bytes(png_bytes)
            self.assertEqual(check.validate_repository(root), [])

            (root / "assets/fake.png").write_bytes(b"\xff\xfe\x00\x01")
            (root / "assets/UPPER.PNG").write_bytes(png_bytes)
            (root / "assets/sub").mkdir()
            (root / "assets/sub/nested.png").write_bytes(png_bytes)
            (skill / "image.png").write_bytes(png_bytes)
            (root / "image.png").write_bytes(png_bytes)
            self.assertCountEqual(check.validate_repository(root), [
                "assets/fake.png: unexpected-binary",
                "assets/UPPER.PNG: unexpected-binary",
                "assets/sub/nested.png: unexpected-binary",
                # validate_skill 已統一輸出相對於 skills/ 的路徑，並由 validate_repository 跳過重複掃描。
                "sample/image.png: unexpected-binary",
                "image.png: unexpected-binary",
            ])


class CheckCliTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "skills").mkdir()
        (self.root / "scripts").mkdir()
        shutil.copyfile(ROOT / "scripts/check.py", self.root / "scripts/check.py")
        notice = b"synthetic notice"
        (self.root / "LICENSE").write_bytes(notice)
        (self.root / "provenance.json").write_text(json.dumps({
            "skills": [], "sourceLicenseSha256": hashlib.sha256(notice).hexdigest(),
        }))

    def run_check(self, *flags):
        return subprocess.run(
            [sys.executable, "scripts/check.py", *flags],
            cwd=self.root, capture_output=True, text=True, timeout=10,
        )

    def test_json_success(self):
        result = self.run_check("--json")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), {"ok": True, "errors": []})

    def test_json_reports_categories_without_sensitive_text(self):
        token = "ghp_" + "x" * 36
        home = "/" + "Users/sample-user"
        (self.root / "sample.md").write_text(token + "\n" + home)
        (self.root / ".env.local").write_text("synthetic")
        (self.root / (token + ".key")).touch()
        nested = self.root / "Users" / "sample-user"
        nested.mkdir(parents=True)
        (nested / "binary.dat").write_bytes(b"\xff")
        result = self.run_check("--json")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "")
        for value in (token, "sample-user", str(self.root)):
            self.assertNotIn(value, result.stdout)
        report = json.loads(result.stdout)
        self.assertIs(report["ok"], False)
        self.assertCountEqual(report["errors"], [
            {"path": "sample.md", "category": "credential-pattern"},
            {"path": "sample.md", "category": "personal-home-path"},
            {"path": ".env.local", "category": "protected-file"},
            {"path": None, "category": "protected-file"},
            {"path": None, "category": "unexpected-binary"},
        ])

    def test_unreadable_bundle_still_produces_json(self):
        (self.root / "provenance.json").unlink()
        result = self.run_check("--json")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), {
            "ok": False, "errors": [{"path": None, "category": "validation-error"}],
        })

    def test_default_diagnostics_stay_on_stderr(self):
        (self.root / ".env").touch()
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, ".env: protected-file\n")


if __name__ == "__main__":
    unittest.main()
