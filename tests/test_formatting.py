from datetime import datetime, timezone
import unittest

from tests.helpers import ROOT  # noqa: F401 — prepares imports

from gitflicForNVDA import formatting as f
from gitflicForNVDA.api import ChangeSet, issue_edit_body, parse_project_ref


class FormattingTests(unittest.TestCase):
    def test_size(self):
        self.assertEqual(f.format_size(0), "0 Б")
        self.assertEqual(f.format_size(1023), "1023 Б")
        self.assertEqual(f.format_size(1024), "1,0 КБ")
        self.assertEqual(f.format_size(1536), "1,5 КБ")

    def test_dates_and_invalid_gitflic_phrase(self):
        self.assertEqual(f.format_datetime("9 time.months time.ago"), "дата неизвестна")
        self.assertEqual(f.format_datetime(""), "дата неизвестна")
        value = datetime(2026, 12, 21, 12, 30, tzinfo=timezone.utc)
        self.assertRegex(f.format_datetime(value.isoformat()), r"^21\.12\.2026, \d\d:\d\d$")
        self.assertRegex(f.format_datetime("2026-12-21T12:30:00.123456Z"), r"^21\.12\.2026, \d\d:\d\d$")

    def test_html_to_text_removes_markup_but_keeps_meaning(self):
        result = f.html_to_text("<p>Первая <b>строка</b>.</p><p>Вторая &laquo;строка&raquo;.</p><ul><li>Один</li><li>Два<br>Три</li></ul>")
        self.assertIn("Первая строка.", result)
        self.assertIn("Вторая «строка».", result)
        self.assertIn("— Один", result)
        self.assertIn("Два\nТри", result)
        self.assertNotIn("<p>", result)

    def test_markdown_cleans_html_fragments(self):
        self.assertEqual(f.markdown_to_text("## Заголовок<br/>Текст &amp; ещё"), "## Заголовок\nТекст & ещё")
        self.assertIn("`code`", f.markdown_to_text("Значение `code` здесь."))

    def test_status_uses_reliable_id_not_odd_server_title(self):
        self.assertEqual(f.status_title({"id": "CLOSED", "title": "Отменена"}), "Закрыто")
        self.assertEqual(f.status_title({"id": "OPENED", "title": "Открыт"}), "Открыто")
        self.assertEqual(f.status_title({"id": "CUSTOM", "title": "На проверке"}), "На проверке")
        self.assertEqual(f.status_title(None), "состояние неизвестно")

    def test_binary_extensions(self):
        self.assertTrue(f.is_probably_binary_path("source/app.apk"))
        self.assertTrue(f.is_probably_binary_path("uploads/ФОТО.JPG"))
        self.assertFalse(f.is_probably_binary_path("README.md"))
        self.assertFalse(f.is_probably_binary_path("gradlew"))
        self.assertFalse(f.is_probably_binary_path(".gitignore"))

    def test_decode_utf8_and_cp1251(self):
        self.assertEqual(f.decode_file_bytes("Привет".encode()).text, "Привет")
        self.assertEqual(f.decode_file_bytes("Привет".encode("cp1251")).encoding, "Windows-1251")
        self.assertEqual(f.decode_file_bytes("Привет".encode("cp1251")).text, "Привет")
        self.assertEqual(f.decode_file_bytes(b"\xef\xbb\xbfhello").text, "hello")
        self.assertIn("hello", f.decode_file_bytes("hello".encode("utf-16")).text)

    def test_decode_truncated_utf8_does_not_turn_into_mojibake(self):
        raw = "Привет".encode("utf-8")
        result = f.decode_file_bytes(raw[:-1])
        self.assertEqual(result.encoding, "UTF-8")
        self.assertEqual(result.text, "Приве")

    def test_binary_detection(self):
        self.assertTrue(f.decode_file_bytes(b"abc\x00def").binary)
        self.assertTrue(f.decode_file_bytes(bytes(range(1, 8)) * 30).binary)

    def test_issue_edit_body_preserves_fields(self):
        current = {
            "title": "Старый заголовок",
            "description": "Старое описание",
            "status": {"id": "OPEN"},
            "assignedUsers": [{"id": "user-1", "username": "alice"}, {"noId": True}],
            "labels": [{"id": "label-1", "title": "bug"}],
        }
        body = issue_edit_body(current, title="Новый")
        self.assertEqual(body["title"], "Новый")
        self.assertEqual(body["description"], "Старое описание")
        self.assertEqual(body["status"], {"id": "OPEN"})
        self.assertEqual(body["assignedUsers"], [{"id": "user-1"}])
        self.assertEqual(body["labels"], [{"id": "label-1"}])
        closed = issue_edit_body(current, status="CLOSED")
        self.assertEqual(closed["title"], current["title"])
        self.assertEqual(closed["status"], {"id": "CLOSED"})
        self.assertEqual(closed["labels"], [{"id": "label-1"}])

    def test_project_reference_parser(self):
        self.assertEqual(parse_project_ref("owner/project"), {"kind": "project", "full_name": "owner/project", "number": None})
        self.assertEqual(parse_project_ref("https://gitflic.ru/project/gitflic/documentation/issue/3?tab=comments")["number"], 3)
        ref = parse_project_ref("gitflic.ru/project/gitflic/documentation/merge-request/480")
        self.assertEqual(ref["kind"], "merge_request")
        self.assertEqual(ref["full_name"], "gitflic/documentation")
        self.assertEqual(parse_project_ref("https://gitflic.ru/project/owner/project.git")["full_name"], "owner/project")
        for invalid in ("", "owner", "https://github.com/owner/project", "owner/project with space", "ftp://gitflic.ru/project/a/b"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    parse_project_ref(invalid)

    def test_issue_text(self):
        issue = {
            "localId": 7,
            "title": "Проверить вывод",
            "description": "Описание с **разметкой**.",
            "status": {"id": "OPEN", "title": "Новая"},
            "userAlias": "author",
            "createdAt": "5 time.months time.ago",
            "assignedUsers": [],
            "labels": [{"title": "bug"}],
        }
        notes = [
            {"message": "<p>Первый комментарий</p><p>Вторая строка</p>", "author": {"username": "commenter"}, "createdAt": "2026-12-21T12:00:00Z"},
        ]
        text = f.format_issue_text(issue, notes)
        self.assertIn("Задача №7: Проверить вывод", text)
        self.assertIn("Состояние: Открыто", text)
        self.assertIn("Автор: author", text)
        self.assertIn("Метки: bug", text)
        self.assertIn("Первый комментарий\n\nВторая строка", text)
        self.assertIn("Автор: commenter", text)
        self.assertNotIn("<p>", text)

    def test_mr_text_with_discussion_and_orall_diff(self):
        mr = {
            "localId": 5,
            "title": "Проверка",
            "description": "Описание **запроса**.",
            "status": {"id": "OPENED", "title": "Открыт"},
            "createdBy": {"fullName": "Анна"},
            "sourceBranch": {"id": "feature"},
            "targetBranch": {"id": "main"},
            "sourceProject": {"alias": "proj", "ownerAlias": "owner"},
            "targetProject": {"alias": "proj", "ownerAlias": "owner"},
            "createdAt": "2026-12-21T12:00:00Z",
            "updatedAt": "2026-12-21T12:05:00Z",
            "hasConflicts": False,
            "labels": [],
            "reviewers": [],
        }
        discussions = [{
            "rootNote": {"message": "<p>Замечание</p>", "author": {"fullName": "Иван"}, "resolved": False, "createdAt": "2026-12-21T12:03:00Z"},
            "replies": [{"message": "Ответ <b>автора</b>", "author": {"username": "anna"}, "createdAt": "2026-12-21T12:04:00Z"}],
        }]
        blob = {
            "filePath": "app.py", "changeType": "MODIFY", "addedLinesCount": 1, "removedLinesCount": 1,
            "lines": [
                {"op": "none", "type": "separator", "body": "@@ -1 +1 @@"},
                {"op": "none", "type": "line", "body": "контекст"},
                {"op": "replace_removed", "type": "line", "body": "было &laquo;так&raquo;"},
                {"op": "replace_add", "type": "line", "body": "стало"},
            ],
        }
        text = f.format_mr_text(mr, discussions, ChangeSet([blob]))
        self.assertIn("Запрос на слияние №5: Проверка", text)
        self.assertIn("Состояние: Открыто", text)
        self.assertIn("Ветки: из feature в main", text)
        self.assertIn("Конфликтов нет.", text)
        self.assertIn("Замечание", text)
        self.assertIn("Ответ автора", text)
        self.assertIn("Контекст: контекст", text)
        self.assertIn("Удалено: было «так»", text)
        self.assertIn("Добавлено: стало", text)
        self.assertIn("@@ -1 +1 @@", text)

    def test_mr_collapsed_and_truncated_notice(self):
        mr = {"localId": 1, "title": "T", "status": {"id": "MERGED"}, "sourceBranch": {"id": "a"}, "targetBranch": {"id": "b"}}
        collapsed = {"filePath": "big.txt", "changeType": "MODIFY", "isCollapsed": True, "lines": [], "addedLinesCount": 2, "removedLinesCount": 1}
        binary = {"filePath": "image.png", "changeType": "ADD", "isBinary": True, "lines": [], "addedLinesCount": 0, "removedLinesCount": 0}
        text = f.format_mr_text(mr, [], ChangeSet([collapsed, binary], truncated=True))
        self.assertIn("не раскрыты сервером", text)
        self.assertIn("Двоичный файл", text)
        self.assertIn("Показана только часть изменённых файлов", text)

    def test_mr_text_shows_known_approval_state_only_when_known(self):
        mr = {"localId": 1, "title": "T", "status": {"id": "OPENED"}, "sourceBranch": {"id": "a"}, "targetBranch": {"id": "b"}}
        text = f.format_mr_text(mr)
        self.assertNotIn("Ваше одобрение", text)
        self.assertIn("Ваше одобрение: есть", f.format_mr_text(mr, my_approval=True))
        self.assertIn("Ваше одобрение: нет", f.format_mr_text(mr, my_approval=False))

    def test_release_label_and_text(self):
        release = {
            "id": "r1",
            "title": "Новый выпуск",
            "tagName": "v1.0",
            "preRelease": False,
            "commitId": "abc123",
            "createdAt": "2026-12-21T12:00:00Z",
            "updatedAt": "2026-12-21T13:00:00Z",
            "description": "<h2>Что нового</h2>\n\nИсправлена ошибка.",
            "attachmentFiles": [
                {"name": "release.zip", "size": 2048, "hashSha256": "ff00"},
            ],
        }
        label = f.format_release_label(release)
        self.assertIn("Тег v1.0: Новый выпуск", label)
        self.assertIn("Стабильный релиз", label)
        text = f.format_release_text(release)
        self.assertIn("Релиз: Новый выпуск", text)
        self.assertIn("Тип: стабильный релиз.", text)
        self.assertIn("Коммит: abc123", text)
        self.assertIn("Что нового", text)
        self.assertIn("Исправлена ошибка.", text)
        self.assertNotIn("<h2>", text)
        self.assertIn("Вложений: 1.", text)
        self.assertIn("release.zip. Размер: 2,0 КБ.", text)
        self.assertIn("SHA-256: ff00", text)
        self.assertIn("Вложений нет.", f.format_release_text({"title": "Пустой", "attachmentFiles": []}))

    def test_pipeline_and_job_formatting(self):
        pipeline = {
            "localId": 7,
            "status": "SUCCESS",
            "duration": 75,
            "commitId": "abc123",
            "ref": "master",
            "source": "PUSH",
            "createdAt": "2026-12-21T12:00:00Z",
            "startedAt": "2026-12-21T12:00:01Z",
            "finishedAt": "2026-12-21T12:00:16Z",
        }
        label = f.format_pipeline_label(pipeline)
        self.assertIn("Конвейер №7: Успешно.", label)
        self.assertIn("Ветка или тег: master", label)
        text = f.format_pipeline_text(pipeline)
        self.assertIn("Источник запуска: отправка коммитов.", text)
        self.assertIn("Длительность: 1 мин 15 с.", text)
        warning = {"localId": 8, "status": "WARNING", "failureReason": "CONFIG_ERROR", "ref": "add/guide"}
        self.assertIn("Причина: ошибка конфигурации.", f.format_pipeline_text(warning))
        self.assertEqual(f.format_pipeline_status("SOMETHING"), "SOMETHING")
        job = {
            "localId": 3,
            "name": "build",
            "stageName": "build",
            "status": "FAILED",
            "ref": "master",
            "pipelineLocalId": 7,
            "startedAt": "2026-12-21T12:00:01Z",
            "finishedAt": "2026-12-21T12:00:16Z",
        }
        job_label = f.format_job_label(job)
        self.assertIn("Задача №3: build.", job_label)
        self.assertIn("Стадия: build.", job_label)
        self.assertIn("Ошибка.", job_label)
        job_text = f.format_job_text(job)
        self.assertIn("Конвейер: №7", job_text)
        self.assertIn("Журнал выполнения API GitFlic не передаёт", job_text)

    def test_discussion_choice_label(self):
        discussion = {
            "rootNote": {
                "message": "<p>Поправить условие в этой строке</p>",
                "author": {"fullName": "Анна"},
                "resolved": False,
            },
            "replies": [],
        }
        label = f.format_discussion_label(discussion, 2)
        self.assertIn("Обсуждение 2, открыто", label)
        self.assertIn("Поправить условие в этой строке", label)
        self.assertIn("Автор: Анна", label)
        self.assertNotIn("<p>", label)
        self.assertNotIn("строке..", label)
        discussion["rootNote"]["resolved"] = True
        self.assertIn("Обсуждение 2, закрыто", f.format_discussion_label(discussion, 2))


if __name__ == "__main__":
    unittest.main()
