"""Optional read-only checks against the real GitFlic service.

Set GITFLIC_TOKEN_FILE to a local file containing an API token to run them.
The token is read from disk and is never printed by the tests.
"""

import os
from pathlib import Path
import unittest

from tests.helpers import ROOT  # noqa: F401 — prepares package import

from gitflicForNVDA.api import GitFlicClient
from gitflicForNVDA.formatting import decode_file_bytes, format_issue_text, format_mr_text


TOKEN_FILE = os.environ.get("GITFLIC_TOKEN_FILE", "")


@unittest.skipUnless(TOKEN_FILE and Path(TOKEN_FILE).is_file(), "GITFLIC_TOKEN_FILE is not configured")
class LiveReadOnlyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        token = Path(TOKEN_FILE).read_text(encoding="utf-8-sig").strip()
        cls.client = GitFlicClient(token)

    def test_identity_and_project_pages(self):
        me = self.client.me()
        self.assertTrue(isinstance(me, dict) and (me.get("username") or me.get("fullName")))
        mine = self.client.projects("my", page=0, size=5)
        self.assertGreaterEqual(mine.total_elements, 0)
        public = self.client.projects("public", query="gitflic", page=0, size=3)
        self.assertGreater(len(public.items), 0)
        self.assertLessEqual(len(public.items), 3)

    def test_read_documentation_file_and_diff(self):
        full = "gitflic/documentation"
        project = self.client.project(full)
        branch = str(project.get("defaultBranch") or "master")
        head = self.client.branch_head(full, branch)
        listing = self.client.files(full, branch, "", page=0, size=20)
        self.assertGreater(len(listing.items), 0)
        files = [item for item in listing.items if not (item.get("isTree") or item.get("tree"))]
        self.assertGreater(len(files), 0)
        # Repositories differ in their readme name; use a real root file.
        candidate = next(
            (item for item in files if str(item.get("path") or "").lower().rsplit("/", 1)[-1].startswith("readme")),
            files[0],
        )
        blob = self.client.fetch_blob(full, head, str(candidate.get("path")), max_bytes=2000)
        decoded = decode_file_bytes(blob.data)
        self.assertFalse(decoded.binary)
        self.assertGreater(len(decoded.text), 20)

        page = self.client.merge_requests(full, "OPENED", page=0, size=10)
        if page.items:
            mr = page.items[0]
            details = self.client.merge_request(full, mr["localId"])
            discussions, discussions_truncated = self.client.merge_request_discussions_all(full, mr["localId"])
            changes = self.client.merge_request_changes_all(full, mr["localId"], max_items=30)
            rendered = format_mr_text(details, discussions, changes, discussions_truncated)
            self.assertIn(str(details.get("localId")), rendered)
            self.assertIn("Изменения в запросе:", rendered)

    def test_issue_and_comments_render(self):
        full = "gitflic/documentation"
        page = self.client.issues(full, status="OPEN", page=0, size=5)
        self.assertGreaterEqual(page.total_elements, 1)
        issue = page.items[0]
        detail = self.client.issue(full, issue["localId"])
        notes, truncated = self.client.issue_notes_all(full, issue["localId"])
        rendered = format_issue_text(detail, notes, truncated)
        self.assertIn(str(issue["localId"]), rendered)
        self.assertIn("Состояние:", rendered)
        self.assertNotIn("<p>", rendered)


if __name__ == "__main__":
    unittest.main()
