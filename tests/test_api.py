import shutil
import unittest
import uuid
from pathlib import Path

from tests.helpers import ROOT, FakeRequester, FakeResponse

import requests

from gitflicForNVDA.api import (
    ApiError,
    ChangeSet,
    GitFlicClient,
    Page,
    friendly_http_error,
    issue_edit_body,
    job_web_url,
    pipeline_web_url,
    release_web_url,
)


class GitFlicClientTests(unittest.TestCase):
    def make_client(self, *responses):
        requester = FakeRequester(responses)
        sleeps = []
        client = GitFlicClient("test-token", request_func=requester, sleep_func=sleeps.append)
        return client, requester, sleeps

    def test_identity_request_and_secret_not_in_repr(self):
        client, requester, _sleeps = self.make_client(FakeResponse(data={"username": "u", "fullName": "Пользователь"}))
        self.assertEqual(client.me()["username"], "u")
        call = requester.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["url"], "https://api.gitflic.ru/user/me")
        self.assertEqual(call["headers"]["Authorization"], "token test-token")
        self.assertEqual(call["headers"]["Accept"], "application/json")
        self.assertNotIn("test-token", repr(client))
        self.assertNotIn("test-token", str(client))

    def test_empty_token_rejected_locally(self):
        with self.assertRaises(ValueError):
            GitFlicClient("   ")

    def test_projects_paging_and_query(self):
        payload = {
            "_embedded": {"projectList": [{"alias": "p1"}, {"alias": "p2"}]},
            "page": {"size": 2, "totalElements": 5, "totalPages": 3, "number": 1},
        }
        client, requester, _ = self.make_client(FakeResponse(data=payload), FakeResponse(data=payload))
        page = client.projects("my", page=1, size=2)
        self.assertEqual([item["alias"] for item in page.items], ["p1", "p2"])
        self.assertTrue(page.has_next)
        self.assertEqual((page.number, page.size, page.total_elements, page.total_pages), (1, 2, 5, 3))
        call = requester.calls[0]
        self.assertEqual(call["url"], "https://api.gitflic.ru/project/my")
        self.assertEqual(call["params"], {"page": 1, "size": 2})
        client.projects("public", query="  gitflic  ", page=0, size=3)
        call = requester.calls[1]
        self.assertEqual(call["url"], "https://api.gitflic.ru/project")
        self.assertEqual(call["params"], {"page": 0, "size": 3, "q": "gitflic"})

    def test_get_retries_on_503_and_honours_retry_after(self):
        client, requester, sleeps = self.make_client(
            FakeResponse(503, {"message": "busy"}, headers={"Retry-After": "2"}),
            FakeResponse(data={"username": "u"}),
        )
        self.assertEqual(client.me()["username"], "u")
        self.assertEqual(len(requester.calls), 2)
        self.assertEqual(sleeps, [2.0])

    def test_get_retries_network_error_with_backoff(self):
        client, requester, sleeps = self.make_client(
            requests.exceptions.ConnectionError("offline"),
            FakeResponse(data={"username": "u"}),
        )
        self.assertEqual(client.me()["username"], "u")
        self.assertEqual(len(requester.calls), 2)
        self.assertEqual(sleeps, [0.5])

    def test_get_network_failure_is_friendly(self):
        client, requester, sleeps = self.make_client(
            requests.exceptions.ConnectionError("x"),
            requests.exceptions.ConnectionError("x"),
            requests.exceptions.ConnectionError("x"),
        )
        with self.assertRaises(ApiError) as caught:
            client.me()
        self.assertEqual(caught.exception.status, None)
        self.assertIn("Не удалось связаться с GitFlic", str(caught.exception))
        self.assertEqual(len(requester.calls), 3)
        self.assertEqual(sleeps, [0.5, 1.0])
        self.assertNotIn("test-token", str(caught.exception))

    def test_timeout_message(self):
        client, requester, sleeps = self.make_client(
            requests.exceptions.Timeout("t"), requests.exceptions.Timeout("t"), requests.exceptions.Timeout("t")
        )
        with self.assertRaises(ApiError) as caught:
            client.me()
        self.assertIn("не ответил вовремя", str(caught.exception))
        self.assertEqual(len(sleeps), 2)

    def test_post_is_not_retried(self):
        client, requester, sleeps = self.make_client(FakeResponse(503, {"message": "busy"}))
        with self.assertRaises(ApiError) as caught:
            client.create_issue("o/p", "Title", "Desc")
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(len(requester.calls), 1)
        self.assertEqual(sleeps, [])

    def test_http_error_messages(self):
        self.assertIn("API-токен", str(friendly_http_error(401)))
        self.assertIn("API-токен", str(friendly_http_error(401, {"message": "token invalid"})))
        merge_error = friendly_http_error(403, {"type": "x.MergeCheckException.type", "detail": "MergeCheckException"})
        self.assertIn("не разрешил слияние", str(merge_error))
        self.assertEqual(merge_error.status, 403)
        validation = friendly_http_error(422, {"message": "Ошибка валидации", "errors": [{"field": "title", "message": "Слишком короткий"}]})
        self.assertIn("title: Слишком короткий", str(validation))
        self.assertIn("код 500", str(friendly_http_error(500)))
        self.assertIn(
            "не принял тип файла",
            str(friendly_http_error(415, {"detail": "Файл: hello.txt имеет неподдерживаемый медиа тип: text/plain"})),
        )

    def test_unexpected_json_is_reported(self):
        client, requester, _ = self.make_client(FakeResponse(200, content=b"<html>oops</html>"))
        with self.assertRaises(ApiError) as caught:
            client.me()
        self.assertIn("неожиданный ответ", str(caught.exception))

    def test_no_content_success_is_none(self):
        client, requester, _ = self.make_client(FakeResponse(204, content=b""))
        self.assertIsNone(client._json("DELETE", "/whatever"))

    def test_branch_head_accepts_embedded_or_plain(self):
        client, requester, _ = self.make_client(
            FakeResponse(data={"_embedded": {"branchList": [{"name": "main", "lastCommit": {"hash": "abc"}}]}}),
        )
        self.assertEqual(client.branch_head("owner/proj", "main"), "abc")
        call = requester.calls[0]
        self.assertEqual(call["url"], "https://api.gitflic.ru/project/owner/proj/branch")
        self.assertEqual(call["params"], {"name": "main"})

    def test_branches_all_paginates_and_deduplicates_nothing(self):
        def first_page():
            return {
                "_embedded": {"branchList": [{"name": "a"}, {"name": "b"}]},
                "page": {"number": 0, "size": 2, "totalElements": 3, "totalPages": 2},
            }

        def second_page():
            return {"_embedded": {"branchList": [{"name": "c"}]}, "page": {"number": 1, "size": 2, "totalElements": 3, "totalPages": 2}}

        client, requester, _ = self.make_client(FakeResponse(data=first_page()), FakeResponse(data=second_page()))
        self.assertEqual([b["name"] for b in client.branches_all("o/p")], ["a", "b", "c"])
        self.assertEqual([call["params"]["page"] for call in requester.calls], [0, 1])

    def test_create_issue_body_and_validation(self):
        client, requester, _ = self.make_client(FakeResponse(data={"localId": 1, "title": "T"}))
        self.assertEqual(client.create_issue("o/p", " T ", " D ")["localId"], 1)
        call = requester.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], "https://api.gitflic.ru/project/o/p/issue")
        self.assertEqual(call["json"], {"title": "T", "description": " D ", "assignedUsers": []})
        with self.assertRaises(ValueError):
            client.create_issue("o/p", "   ", "D")
        self.assertEqual(len(requester.calls), 1)

    def test_edit_issue_reads_current_and_preserves_other_fields(self):
        current = {
            "title": "Старое", "description": "Описание", "status": {"id": "OPEN"},
            "assignedUsers": [{"id": "u1", "username": "alice"}],
            "labels": [{"id": "l1", "title": "bug"}],
        }

        def responder(method, url, **kwargs):
            if method == "GET":
                return FakeResponse(data=current)
            return FakeResponse(data={"localId": 9, **current, "title": "Новое", "status": {"id": "CLOSED"}})

        requester = FakeRequester([responder, responder])
        client = GitFlicClient("test-token", request_func=requester)
        result = client.edit_issue("o/p", 9, title="Новое", status="CLOSED")
        self.assertEqual(result["status"], {"id": "CLOSED"})
        self.assertEqual(requester.calls[0]["method"], "GET")
        self.assertEqual(requester.calls[1]["method"], "PUT")
        self.assertEqual(requester.calls[1]["url"], "https://api.gitflic.ru/project/o/p/issue/9/edit")
        self.assertEqual(
            requester.calls[1]["json"],
            {
                "title": "Новое", "description": "Описание", "status": {"id": "CLOSED"},
                "assignedUsers": [{"id": "u1"}], "labels": [{"id": "l1"}],
            },
        )

    def test_add_issue_comment(self):
        client, requester, _ = self.make_client(FakeResponse(data={"ok": True}))
        client.add_issue_comment("o/p", 7, "  Текст  ")
        call = requester.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], "https://api.gitflic.ru/project/o/p/issue-discussion/7/create")
        self.assertEqual(call["json"], {"note": "Текст"})
        with self.assertRaises(ValueError):
            client.add_issue_comment("o/p", 7, "  ")

    def test_add_merge_request_comment(self):
        client, requester, _ = self.make_client(FakeResponse(data={"uuid": "x"}))
        client.add_merge_request_comment("o/p", 3, " Комментарий ")
        call = requester.calls[0]
        self.assertEqual(call["url"], "https://api.gitflic.ru/project/o/p/merge-request/3/discussions/create")
        self.assertEqual(call["json"], {"message": "Комментарий"})

    def test_merge_and_close_merge_request(self):
        client, requester, _ = self.make_client(
            FakeResponse(data={"localId": 2, "status": {"id": "MERGED"}}),
            FakeResponse(data={"localId": 4, "status": {"id": "CLOSED"}}),
        )
        self.assertEqual(client.merge_merge_request("o/p", 2)["status"]["id"], "MERGED")
        self.assertEqual(requester.calls[0]["url"], "https://api.gitflic.ru/project/o/p/merge-request/2/merge")
        self.assertEqual(requester.calls[0]["json"], {})
        self.assertEqual(client.close_merge_request("o/p", 4)["status"]["id"], "CLOSED")
        self.assertEqual(requester.calls[1]["url"], "https://api.gitflic.ru/project/o/p/merge-request/4/close")
        self.assertEqual(requester.calls[1]["json"], {})

    def test_merge_message_is_optional(self):
        client, requester, _ = self.make_client(FakeResponse(data={"status": {"id": "MERGED"}}))
        client.merge_merge_request("o/p", 2, "Итог изменений")
        self.assertEqual(requester.calls[0]["json"], {"commitMessage": "Итог изменений"})

    def test_toggle_merge_request_approval_uses_approve_endpoint(self):
        client, requester, _ = self.make_client(
            FakeResponse(data={"approved": True, "mergeRequestModel": {"localId": 3}}),
            FakeResponse(data={"approved": False, "mergeRequestModel": {"localId": 3}}),
        )
        self.assertIs(client.toggle_merge_request_approval("o/p", 3), True)
        self.assertIs(client.toggle_merge_request_approval("o/p", 3), False)
        for call in requester.calls:
            self.assertEqual(call["method"], "POST")
            self.assertEqual(call["url"], "https://api.gitflic.ru/project/o/p/merge-request/3/approve")
            self.assertEqual(call["json"], {})

    def test_edit_merge_request_reads_current_and_sends_full_body(self):
        current = {
            "id": "mr-uuid",
            "localId": 5,
            "title": "Старое",
            "description": "Прежнее описание",
            "targetBranch": {"id": "main", "title": "main"},
            "sourceProject": {"id": "project-id"},
            "targetProject": {"id": "project-id"},
            "squashCommit": False,
            "removeSourceBranch": True,
        }
        client, requester, _ = self.make_client(
            FakeResponse(data=current),
            FakeResponse(data={**current, "title": "Новое", "description": "Новое описание"}),
        )
        result = client.edit_merge_request("o/p", 5, title=" Новое ", description="Новое описание")
        self.assertEqual(result["title"], "Новое")
        self.assertEqual(requester.calls[0]["method"], "GET")
        self.assertEqual(requester.calls[0]["url"], "https://api.gitflic.ru/project/o/p/merge-request/5")
        self.assertEqual(requester.calls[1]["method"], "PUT")
        self.assertEqual(requester.calls[1]["url"], "https://api.gitflic.ru/project/o/p/merge-request")
        self.assertEqual(
            requester.calls[1]["json"],
            {
                "id": "mr-uuid",
                "title": "Новое",
                "description": "Новое описание",
                "targetBranch": {"id": "main"},
                "sourceProject": {"id": "project-id"},
                "targetProject": {"id": "project-id"},
                "squashCommit": False,
                "removeSourceBranch": True,
            },
        )
        with self.assertRaises(ValueError):
            client.edit_merge_request("o/p", 5)
        self.assertEqual(len(requester.calls), 2)

    def test_edit_merge_request_rejects_incomplete_current_data(self):
        client, requester, _ = self.make_client(FakeResponse(data={"id": "mr-uuid", "title": "T"}))
        with self.assertRaises(ValueError):
            client.edit_merge_request("o/p", 5, title="Новое")
        self.assertEqual(len(requester.calls), 1)

    def test_create_merge_request_sends_branch_and_project_ids(self):
        empty_page = {
            "_embedded": {"mergeRequestModelList": []},
            "page": {"number": 0, "size": 100, "totalElements": 0, "totalPages": 0},
        }
        created = {
            "localId": 8,
            "title": "Новый",
            "sourceBranch": {"id": "feature"},
            "targetBranch": {"id": "master"},
        }
        client, requester, _ = self.make_client(
            FakeResponse(data={"id": "project-uuid"}),
            FakeResponse(data=empty_page),
            FakeResponse(data=created),
        )
        result = client.create_merge_request("o/p", " Новый ", "Описание", "feature", "master")
        self.assertEqual(result["localId"], 8)
        self.assertEqual([call["method"] for call in requester.calls], ["GET", "GET", "POST"])
        self.assertEqual(requester.calls[0]["url"], "https://api.gitflic.ru/project/o/p")
        self.assertEqual(requester.calls[1]["params"], {"page": 0, "size": 100, "status": "OPENED"})
        call = requester.calls[2]
        self.assertEqual(call["url"], "https://api.gitflic.ru/project/o/p/merge-request")
        self.assertEqual(
            call["json"],
            {
                "title": "Новый",
                "description": "Описание",
                "sourceBranch": {"id": "feature"},
                "targetBranch": {"id": "master"},
                "sourceProject": {"id": "project-uuid"},
                "targetProject": {"id": "project-uuid"},
                "squashCommit": False,
                "removeSourceBranch": False,
                "assignedUsers": [],
            },
        )
        with self.assertRaises(ValueError):
            client.create_merge_request("o/p", "Новый", "", "main", "main")
        self.assertEqual(len(requester.calls), 3)

    def test_create_merge_request_recovers_when_created_despite_500(self):
        old = {
            "localId": 1,
            "title": "Старый",
            "sourceBranch": {"id": "old"},
            "targetBranch": {"id": "master"},
        }
        new = {
            "localId": 9,
            "title": "Новый",
            "sourceBranch": {"id": "feature"},
            "targetBranch": {"id": "master"},
            "status": {"id": "OPENED"},
        }
        page_before = {
            "_embedded": {"mergeRequestModelList": [old]},
            "page": {"number": 0, "size": 100, "totalElements": 1, "totalPages": 1},
        }
        page_after = {
            "_embedded": {"mergeRequestModelList": [new, old]},
            "page": {"number": 0, "size": 100, "totalElements": 2, "totalPages": 1},
        }
        client, requester, _ = self.make_client(
            FakeResponse(data={"id": "project-uuid"}),
            FakeResponse(data=page_before),
            FakeResponse(500, {"message": "error", "type": "java.lang.NullPointerException"}),
            FakeResponse(data=page_after),
        )
        result = client.create_merge_request("o/p", "Новый", "", "feature", "master")
        self.assertEqual(result["localId"], 9)
        self.assertEqual([call["method"] for call in requester.calls], ["GET", "GET", "POST", "GET"])
        self.assertEqual(sum(1 for call in requester.calls if call["method"] == "POST"), 1)

    def test_create_merge_request_reports_500_when_no_request_appeared(self):
        page = {
            "_embedded": {"mergeRequestModelList": []},
            "page": {"number": 0, "size": 100, "totalElements": 0, "totalPages": 0},
        }
        client, requester, _ = self.make_client(
            FakeResponse(data={"id": "project-uuid"}),
            FakeResponse(data=page),
            FakeResponse(500, {"message": "error", "type": "java.lang.NullPointerException"}),
            FakeResponse(data=page),
        )
        with self.assertRaises(ApiError) as caught:
            client.create_merge_request("o/p", "Новый", "", "feature", "master")
        self.assertEqual(caught.exception.status, 500)
        self.assertEqual(sum(1 for call in requester.calls if call["method"] == "POST"), 1)

    def test_duplicate_merge_request_has_clear_message(self):
        error = friendly_http_error(
            409,
            {"type": "x.MergeRequestAlreadyExistsException.type", "detail": "MergeRequestAlreadyExistsException"},
        )
        self.assertIn("уже существует", str(error))
        self.assertEqual(error.status, 409)

    def test_fetch_blob_respects_limit_and_headers(self):
        client, requester, _ = self.make_client(FakeResponse(raw_chunks=[b"abcd", b"efgh", b"ijkl"]))
        content = client.fetch_blob("o/p", "abc123", "dir/Файл.txt", max_bytes=7)
        self.assertEqual(content.data, b"abcdefg")
        self.assertTrue(content.truncated)
        call = requester.calls[0]
        self.assertEqual(call["url"], "https://api.gitflic.ru/project/o/p/blob")
        self.assertEqual(call["params"], {"commitHash": "abc123", "file": "dir/Файл.txt"})
        self.assertEqual(call["headers"]["Accept"], "*/*")
        self.assertTrue(call["stream"])

    def test_fetch_blob_not_truncated_exact_limit(self):
        client, _requester, _ = self.make_client(FakeResponse(raw_chunks=[b"abc", b"de"]))
        content = client.fetch_blob("o/p", "h", "f", max_bytes=5)
        self.assertEqual(content.data, b"abcde")
        self.assertFalse(content.truncated)

    def test_download_blob_writes_atomically(self):
        # A plain unique folder under the project is used instead of tempfile:
        # some restricted Windows sandboxes deny chmod on tempfile directories.
        folder = ROOT / ".testtmp" / f"download-{uuid.uuid4().hex}"
        try:
            target = folder / "sub" / "файл.bin"
            client, requester, _ = self.make_client(FakeResponse(raw_chunks=[b"one", b"two"]))
            size = client.download_blob("o/p", "hash", "file.bin", str(target))
            self.assertEqual(size, 6)
            self.assertEqual(target.read_bytes(), b"onetwo")
            self.assertFalse(Path(str(target) + ".part").exists())
            call = requester.calls[0]
            self.assertEqual(call["url"], "https://api.gitflic.ru/project/o/p/blob/download")
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_expand_collapsed_change(self):
        mr = {"sourceBranch": {"hash": "newhash"}, "targetBranch": {"hash": "oldhash"}}
        blob = {"id": "b1", "filePath": "a.txt", "isCollapsed": True, "lines": [], "addedLinesCount": 1, "removedLinesCount": 0, "changeType": "MODIFY"}
        detail = {"id": "b1", "addedLinesCount": 1, "removedLinesCount": 0, "lines": [{"op": "replace_add", "body": "new"}], "isCollapsed": False, "isLarge": False, "headers": ["h"]}
        client, requester, _ = self.make_client(FakeResponse(data=detail))
        expanded = client.expand_merge_request_changes("o/p", 3, ChangeSet([blob], True), merge_request=mr)
        self.assertEqual(expanded.blobs[0]["lines"][0]["body"], "new")
        self.assertFalse(expanded.blobs[0]["isCollapsed"])
        self.assertEqual(expanded.blobs[0]["headers"], ["h"])
        self.assertTrue(expanded.truncated)
        call = requester.calls[0]
        self.assertEqual(call["url"], "https://api.gitflic.ru/project/o/p/branch/compare/file")
        self.assertEqual(call["params"], {"filePath": "a.txt", "baseHash": "oldhash", "compareHash": "newhash"})

    def test_expand_does_not_mix_inconsistent_diff(self):
        mr = {"sourceBranch": {"hash": "new"}, "targetBranch": {"hash": "old"}}
        blob = {"id": "b1", "filePath": "a.txt", "isCollapsed": True, "lines": [], "addedLinesCount": 1, "removedLinesCount": 0}
        detail = {"id": "b2", "addedLinesCount": 2, "removedLinesCount": 0, "lines": [{"op": "replace_add", "body": "different"}]}
        client, _requester, _ = self.make_client(FakeResponse(data=detail))
        expanded = client.expand_merge_request_changes("o/p", 3, ChangeSet([blob]), merge_request=mr)
        self.assertEqual(expanded.blobs[0]["lines"], [])

    def test_page_has_next_and_empty_embedded(self):
        client, _requester, _ = self.make_client(FakeResponse(data={"page": {"size": 30, "totalElements": 0, "totalPages": 0, "number": 0}}))
        page = client.issues("o/p")
        self.assertEqual(page.items, [])
        self.assertFalse(page.has_next)

    def test_issue_notes_accepts_uppercase_embedded_key(self):
        payload = {"_embedded": {"IssueDiscussionList": [{"message": "x"}]}, "page": {"size": 100, "number": 0, "totalElements": 1, "totalPages": 1}}
        client, _requester, _ = self.make_client(FakeResponse(data=payload))
        page = client.issue_notes("o/p", 1)
        self.assertEqual(page.items[0]["message"], "x")

    def test_mr_changes_reads_top_level_commit_blobs(self):
        payload = {"commitBlobs": [{"filePath": "a"}], "totalAddedLines": 2, "totalRemovedLines": 1, "page": {"size": 100, "number": 0, "totalElements": 1, "totalPages": 1}}
        client, requester, _ = self.make_client(FakeResponse(data=payload))
        page = client.merge_request_changes("o/p", 3)
        self.assertEqual(page.items[0]["filePath"], "a")
        self.assertEqual(requester.calls[0]["url"], "https://api.gitflic.ru/project/o/p/merge-request/3/changes")

    def test_releases_page_and_detail(self):
        payload = {
            "_embedded": {"releaseTagModelList": [{"id": "r1", "title": "Релиз"}]},
            "page": {"number": 0, "size": 10, "totalElements": 15, "totalPages": 2},
        }
        client, requester, _ = self.make_client(
            FakeResponse(data=payload),
            FakeResponse(data={"id": "r1", "title": "Релиз", "attachmentFiles": []}),
        )
        page = client.releases("o/p", page=1, size=10)
        self.assertEqual(page.items[0]["title"], "Релиз")
        self.assertTrue(page.has_next)
        self.assertEqual(requester.calls[0]["url"], "https://api.gitflic.ru/project/o/p/release")
        self.assertEqual(requester.calls[0]["params"], {"page": 1, "size": 10})
        release = client.release("o/p", "r1")
        self.assertEqual(release["id"], "r1")
        self.assertEqual(requester.calls[1]["url"], "https://api.gitflic.ru/project/o/p/release/r1")

    def test_pipelines_jobs_and_job_detail(self):
        pipelines_payload = {
            "_embedded": {"restPipelineModelList": [{"localId": 7, "status": "SUCCESS"}]},
            "page": {"number": 0, "size": 10, "totalElements": 1, "totalPages": 1},
        }
        jobs_payload = {
            "_embedded": {"restPipelineJobModelList": [{"localId": 3, "name": "build"}]},
            "page": {"number": 0, "size": 100, "totalElements": 1, "totalPages": 1},
        }
        client, requester, _ = self.make_client(
            FakeResponse(data=pipelines_payload),
            FakeResponse(data=jobs_payload),
            FakeResponse(data={"localId": 3, "name": "build", "status": "FAILED"}),
        )
        page = client.pipelines("o/p", branch="feature/x", page=1, size=10)
        self.assertEqual(page.items[0]["localId"], 7)
        self.assertEqual(requester.calls[0]["url"], "https://api.gitflic.ru/project/o/p/cicd/pipeline")
        self.assertEqual(
            requester.calls[0]["params"],
            {"page": 1, "size": 10, "branch": "feature/x"},
        )
        jobs = client.pipeline_jobs("o/p", 7, page=0, size=100)
        self.assertEqual(jobs.items[0]["name"], "build")
        self.assertEqual(
            requester.calls[1]["url"],
            "https://api.gitflic.ru/project/o/p/cicd/pipeline/7/jobs",
        )
        job = client.job("o/p", 3)
        self.assertEqual(job["status"], "FAILED")
        self.assertEqual(requester.calls[2]["url"], "https://api.gitflic.ru/project/o/p/cicd/job/3")

    def test_pipelines_tag_filter_and_web_urls(self):
        payload = {"_embedded": {"restPipelineModelList": []}, "page": {"number": 0, "size": 30, "totalElements": 0, "totalPages": 0}}
        client, requester, _ = self.make_client(FakeResponse(data=payload))
        client.pipelines("o/p", tag="v1.2.3")
        self.assertEqual(requester.calls[0]["params"], {"page": 0, "size": 30, "tag": "v1.2.3"})
        self.assertEqual(release_web_url("o/p", "rel uuid"), "https://gitflic.ru/project/o/p/release/rel%20uuid")
        self.assertEqual(pipeline_web_url("o/p", 7), "https://gitflic.ru/project/o/p/ci-cd/pipeline/7/")
        self.assertEqual(job_web_url("o/p", 3), "https://gitflic.ru/project/o/p/ci-cd/job/3/")

    def test_merge_request_discussion_reply_and_resolve(self):
        client, requester, _ = self.make_client(
            FakeResponse(data={"uuid": "reply-uuid", "message": "Ответ"}),
            FakeResponse(data={"uuid": "root-uuid", "resolved": True}),
        )
        reply = client.reply_to_merge_request_discussion("o/p", 5, "root-uuid", " Ответ ")
        self.assertEqual(reply["uuid"], "reply-uuid")
        call = requester.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(
            call["url"],
            "https://api.gitflic.ru/project/o/p/merge-request/5/discussions/reply",
        )
        self.assertEqual(call["json"], {"discussionUuid": "root-uuid", "message": "Ответ"})
        resolved = client.resolve_merge_request_discussion("o/p", 5, "root-uuid")
        self.assertEqual(resolved["resolved"], True)
        call = requester.calls[1]
        self.assertEqual(
            call["url"],
            "https://api.gitflic.ru/project/o/p/merge-request/5/discussions/resolve/root-uuid",
        )
        self.assertEqual(call["json"], {})
        with self.assertRaises(ValueError):
            client.reply_to_merge_request_discussion("o/p", 5, "root-uuid", "   ")
        with self.assertRaises(ValueError):
            client.resolve_merge_request_discussion("o/p", 5, "")
        self.assertEqual(len(requester.calls), 2)

    def test_create_and_edit_release(self):
        created = {
            "id": "rel-uuid",
            "title": "Новый релиз",
            "description": "Описание",
            "tagName": "v1.0",
            "preRelease": True,
            "attachmentFiles": [],
        }
        client, requester, _ = self.make_client(
            FakeResponse(data=created),
            FakeResponse(data=created),
            FakeResponse(data={**created, "title": "Исправленный", "preRelease": False}),
        )
        result = client.create_release("o/p", " Новый релиз ", " v1.0 ", "Описание", pre_release=True)
        self.assertEqual(result["id"], "rel-uuid")
        call = requester.calls[0]
        self.assertEqual(call["url"], "https://api.gitflic.ru/project/o/p/release")
        self.assertEqual(
            call["json"],
            {
                "title": "Новый релиз",
                "description": "Описание",
                "tagName": "v1.0",
                "preRelease": True,
                "attachProjectArchive": False,
            },
        )
        edited = client.edit_release(
            "o/p",
            "rel-uuid",
            title="Исправленный",
            pre_release=False,
        )
        self.assertEqual(edited["title"], "Исправленный")
        self.assertEqual(requester.calls[1]["method"], "GET")
        self.assertEqual(requester.calls[1]["url"], "https://api.gitflic.ru/project/o/p/release/rel-uuid")
        self.assertEqual(requester.calls[2]["method"], "PUT")
        self.assertEqual(
            requester.calls[2]["json"],
            {
                "title": "Исправленный",
                "description": "Описание",
                "tagName": "v1.0",
                "preRelease": False,
            },
        )
        with self.assertRaises(ValueError):
            client.create_release("o/p", "   ", "v1.0")
        with self.assertRaises(ValueError):
            client.edit_release("o/p", "rel-uuid")

    def test_add_release_file_uploads_multipart(self):
        folder = ROOT / ".testtmp" / f"release-upload-{uuid.uuid4().hex}"
        folder.mkdir(parents=True, exist_ok=True)
        try:
            source = folder / "release.zip"
            source.write_bytes(b"PK\x03\x04test")
            client, requester, _ = self.make_client(
                FakeResponse(data={"id": "rel-uuid", "attachmentFiles": [{"name": "release.zip"}]})
            )
            result = client.add_release_file("o/p", "rel-uuid", str(source))
            self.assertEqual(result["attachmentFiles"][0]["name"], "release.zip")
            call = requester.calls[0]
            self.assertEqual(call["method"], "POST")
            self.assertEqual(
                call["url"],
                "https://api.gitflic.ru/project/o/p/release/rel-uuid/file",
            )
            self.assertEqual(call["headers"]["Authorization"], "token test-token")
            name, stream, content_type = call["files"]["files"]
            self.assertEqual(name, "release.zip")
            self.assertIn(content_type, ("application/zip", "application/x-zip-compressed"))
            self.assertTrue(stream.closed)
        finally:
            shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
