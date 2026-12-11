import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as award_app


class PresentationTests(unittest.TestCase):
    def test_winner_is_placed_close_to_its_category_and_coordinates_can_be_overridden(self):
        steps = [
            {"id": "opening", "type": "intro"},
            {"id": "food", "type": "category"},
            {"id": "prize", "type": "winner", "category_id": "food"},
            {"id": "next", "type": "category", "coordinates": {"x": 123}},
        ]

        result = award_app._coordinates_for(steps)

        self.assertEqual(result[1]["coordinates"]["x"], 2000)
        self.assertEqual(result[2]["coordinates"]["x"], 2650)
        self.assertEqual(result[2]["coordinates"]["scale"], 0.2)
        self.assertEqual(result[2]["coordinates"]["rotate"], 8)
        self.assertEqual(result[3]["coordinates"]["x"], 123)

    def test_editor_adds_winner_and_category_delete_removes_related_winners(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            awards_file = Path(temporary_directory) / "awards.json"
            awards_file.write_text(
                json.dumps({"title": "Test", "steps": [
                    {"id": "opening", "type": "intro"},
                    {"id": "food", "type": "category", "title": "Snack", "nominees": []},
                    {"id": "ending", "type": "outro"},
                ]}),
                encoding="utf-8",
            )
            with patch.object(award_app, "AWARDS_FILE", awards_file):
                client = TestClient(award_app.app, follow_redirects=False)
                response = client.post("/edit/steps", data={
                    "type": "winner", "category_id": "food", "name": "Mia", "citation": "Gold!"
                })
                self.assertEqual(response.status_code, 303)
                stored = json.loads(awards_file.read_text(encoding="utf-8"))
                self.assertEqual(stored["steps"][2]["name"], "Mia")
                client.post("/edit/steps/food/delete")
                stored = json.loads(awards_file.read_text(encoding="utf-8"))
                self.assertEqual([step["id"] for step in stored["steps"]], ["opening", "ending"])

    def test_local_vendor_assets_are_served_without_remote_dependencies(self):
        client = TestClient(award_app.app)

        for asset in ("impress.js", "confetti.browser.min.js"):
            response = client.get(f"/static/vendor/{asset}")
            self.assertEqual(response.status_code, 200)
            self.assertGreater(len(response.content), 1000)

        self.assertEqual(award_app._asset_path("/static/images/../audio/secret.mp3"), "")
        self.assertEqual(award_app._audio_path("/static/audio/../images/secret.jpg"), "")

    def test_editor_and_presentation_render_from_json(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            awards_file = Path(temporary_directory) / "awards.json"
            awards_file.write_text(json.dumps({"title": "Test show", "steps": [
                {"id": "opening", "type": "intro", "title": "Hello", "subtitle": "Ready?"},
                {"id": "food", "type": "category", "title": "Snack", "description": "Test", "nominees": [{"name": "Mia"}]},
                {"id": "prize", "type": "winner", "category_id": "food", "name": "Mia", "citation": "Great"},
                {"id": "ending", "type": "outro", "title": "Thanks"},
            ]}), encoding="utf-8")
            with patch.object(award_app, "AWARDS_FILE", awards_file):
                client = TestClient(award_app.app)
                self.assertIn("data-scale=\"0.2\"", client.get("/").text)
                self.assertEqual(client.get("/edit").status_code, 200)

    def test_editor_adds_category_and_parses_nominee_image_paths(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            awards_file = Path(temporary_directory) / "awards.json"
            images_directory = Path(temporary_directory) / "images"
            awards_file.write_text(json.dumps({"title": "Test", "steps": [
                {"id": "opening", "type": "intro"},
                {"id": "ending", "type": "outro"},
            ]}), encoding="utf-8")
            with patch.object(award_app, "AWARDS_FILE", awards_file), patch.object(award_app, "IMAGES_DIR", images_directory):
                client = TestClient(award_app.app, follow_redirects=False)
                response = client.post("/edit/steps", data={
                    "type": "category",
                    "title": "Tanzfläche",
                    "description": "Beste Moves",
                    "nominees": "Mia\nBen | /static/images/ben.jpg",
                }, files={"image": ("trophy.png", b"\x89PNG\r\n\x1a\n", "image/png")})
                self.assertEqual(response.status_code, 303)
                stored = json.loads(awards_file.read_text(encoding="utf-8"))
                category = stored["steps"][1]
                self.assertEqual(category["title"], "Tanzfläche")
                self.assertEqual(category["nominees"][0], {"name": "Mia"})
                self.assertEqual(category["nominees"][1], {"name": "Ben", "image": "/static/images/ben.jpg"})
                self.assertTrue(category["image"].startswith("/static/images/"))
                self.assertTrue((images_directory / Path(category["image"]).name).is_file())


if __name__ == "__main__":
    unittest.main()