import io
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import app as app_module


class AppFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_db = app_module.DATABASE
        self.orig_upload = app_module.UPLOAD_FOLDER
        app_module.DATABASE = os.path.join(self.temp_dir.name, "test.db")
        app_module.UPLOAD_FOLDER = os.path.join(self.temp_dir.name, "uploads")
        os.makedirs(app_module.UPLOAD_FOLDER, exist_ok=True)
        app_module.create_database()

        self.app = app_module.app
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        app_module.DATABASE = self.orig_db
        app_module.UPLOAD_FOLDER = self.orig_upload
        self.temp_dir.cleanup()

    def _register_and_login(self):
        reg_resp = self.client.post("/register", data={
            "name": "Tester",
            "email": "tester@example.com",
            "password": "secret123",
            "education": "B.Tech CS",
            "skills": "Python, SQL, Flask",
            "career_goal": "AI Engineer",
        }, follow_redirects=False)
        self.assertEqual(reg_resp.status_code, 302)

        login_resp = self.client.post("/login", data={
            "email": "tester@example.com",
            "password": "secret123",
        }, follow_redirects=False)
        self.assertEqual(login_resp.status_code, 302)

    def test_home_and_health_load(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)

        for endpoint in ("/health", "/api/health"):
            health = self.client.get(endpoint)
            self.assertEqual(health.status_code, 200)
            payload = health.get_json()
            self.assertEqual(payload["flask"], "running")
            self.assertEqual(payload["database"], "connected")

    def test_all_authenticated_pages_load(self):
        self._register_and_login()

        dashboard_response = self.client.get("/dashboard")
        self.assertEqual(dashboard_response.status_code, 200)
        html = dashboard_response.get_data(as_text=True)
        self.assertIn("Welcome, Tester", html)
        self.assertIn("tester@example.com", html)

        for route in (
            "/career",
            "/assessment",
            "/coding-practice",
            "/interview",
            "/resume-analyzer",
            "/ai-assistant",
            "/result",
        ):
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200, f"Route failed: {route}")

    def test_resume_analyzer_parses_uploaded_file(self):
        self._register_and_login()
        resume_bytes = (
            b"Alex Student\n"
            b"Education: B.Tech Computer Science\n"
            b"Skills: Python, Flask, SQL, HTML, CSS, Machine Learning\n"
            b"Projects: Built AI Career App, improved speed by 35%.\n"
            b"GitHub: https://github.com/example\n"
        )
        resp = self.client.post(
            "/resume-analyzer",
            data={"resume": (io.BytesIO(resume_bytes), "resume.txt")},
            content_type="multipart/form-data",
        )
        self.assertEqual(resp.status_code, 200)
        text = resp.get_data(as_text=True)
        self.assertIn("Resume Analysis Result", text)
        self.assertIn("Python", text)
        self.assertIn("Flask", text)

    def test_save_assessment_and_result(self):
        self._register_and_login()
        save_resp = self.client.post("/api/save-assessment", json={
            "score": 68,
            "total": 80,
            "percentage": 85,
            "performance": "Excellent Match!",
            "career": "AI / ML Developer",
        })
        self.assertEqual(save_resp.status_code, 200)

        res_page = self.client.get("/result")
        self.assertEqual(res_page.status_code, 200)
        html = res_page.get_data(as_text=True)
        self.assertIn("68 / 80", html)
        self.assertIn("85%", html)
        self.assertIn("AI / ML Developer", html)

    def test_ai_chat_and_clear(self):
        unauth = self.client.post("/api/chat", json={"message": "Hi"})
        self.assertEqual(unauth.status_code, 401)

        self._register_and_login()

        mock_response = MagicMock()
        mock_response.text = "Learn Python basics, functions, and Flask."
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = mock_response

        with patch.object(app_module, "gemini_client", mock_client):
            chat_resp = self.client.post("/api/chat", json={"message": "Python roadmap?"})
            self.assertEqual(chat_resp.status_code, 200)
            self.assertIn("Python", chat_resp.get_json()["answer"])

            chunk = MagicMock()
            chunk.text = "Step 1: Learn Python."
            mock_client.models.generate_content_stream.return_value = [chunk]
            stream_resp = self.client.post("/api/chat/stream", json={"message": "Stream test"})
            self.assertEqual(stream_resp.status_code, 200)
            self.assertIn("Step 1: Learn Python.", stream_resp.get_data(as_text=True))

            self.assertIn("Python", app_module.generate_ai_response("Hello"))

        clear_resp = self.client.post("/api/clear-chat")
        self.assertEqual(clear_resp.status_code, 200)


if __name__ == "__main__":
    unittest.main()
