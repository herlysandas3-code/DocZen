from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from app.config import DEFAULT_CLOUDFLARE_IMAGE_MODEL
from app.models import (
    AppSettings,
    ImageGenerationSettings,
    ImageGenerateRequest,
    OneShotDocumentaryRequest,
    RenderSettings,
    ScheduleCreateRequest,
    ScheduleRule,
    ScriptGenerateRequest,
    default_secret_billionaire_characters,
    SimpleGenerateRequest,
    TTSGenerateRequest,
)
from app.services import image_gen
from app.settings_store import load_settings


class CloudflareImageGenerationTests(unittest.IsolatedAsyncioTestCase):
    def _client(self, response: httpx.Response) -> AsyncMock:
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.__aexit__.return_value = False
        client.post.return_value = response
        return client

    async def test_generate_image_calls_cloudflare_and_saves_image(self) -> None:
        image_bytes = b"\x89PNG\r\n\x1a\ncloudflare-image"
        response = httpx.Response(
            200,
            json={"success": True, "result": {"image": base64.b64encode(image_bytes).decode()}},
            request=httpx.Request("POST", "https://api.cloudflare.com/"),
        )
        client = self._client(response)
        settings = SimpleNamespace(
            image_generation=ImageGenerationSettings(
                account_id="a" * 32,
                api_token="cloudflare-test-token",
            )
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            project_path = Path(temp_dir) / "project"
            (project_path / "assets").mkdir(parents=True)
            with (
                patch.object(image_gen, "load_settings", return_value=settings),
                patch.object(image_gen, "project_dir", return_value=project_path),
                patch.object(
                    image_gen,
                    "_normalize_image_aspect_sync",
                    side_effect=lambda path, _aspect: path,
                ),
                patch("app.services.image_gen.httpx.AsyncClient", return_value=client),
            ):
                result = await image_gen.generate_cloudflare_image(
                    prompt="A quiet mountain lake",
                    project_id="test-project",
                    scene_id="scene-1",
                    aspect_ratio="16:9",
                )

            saved_path = Path(result["image_path"])
            self.assertEqual(saved_path.read_bytes(), image_bytes)
            self.assertEqual(result["model"], DEFAULT_CLOUDFLARE_IMAGE_MODEL)
            self.assertEqual(
                result["image_url"],
                f"/projects/test-project/assets/{saved_path.name}",
            )

        self.assertEqual(
            client.post.call_args.args[0],
            "https://api.cloudflare.com/client/v4/accounts/"
            f"{'a' * 32}/ai/run/{DEFAULT_CLOUDFLARE_IMAGE_MODEL}",
        )
        self.assertEqual(
            client.post.call_args.kwargs["headers"],
            {"Authorization": "Bearer cloudflare-test-token"},
        )
        form = client.post.call_args.kwargs["files"]
        self.assertEqual(form["width"], (None, "1536"))
        self.assertEqual(form["height"], (None, "864"))
        self.assertIn("Photorealistic professional documentary photograph", form["prompt"][1])
        self.assertIn("widescreen 16:9", form["prompt"][1])

    async def test_generate_image_sends_resized_reference_as_multipart_image(self) -> None:
        image_bytes = b"\x89PNG\r\n\x1a\ncloudflare-image"
        response = httpx.Response(
            200,
            json={"success": True, "result": {"image": base64.b64encode(image_bytes).decode()}},
            request=httpx.Request("POST", "https://api.cloudflare.com/"),
        )
        client = self._client(response)
        settings = SimpleNamespace(
            image_generation=ImageGenerationSettings(
                account_id="a" * 32,
                api_token="cloudflare-test-token",
            )
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            project_path = Path(temp_dir) / "project"
            (project_path / "assets").mkdir(parents=True)
            source_path = Path(temp_dir) / "reference.jpg"
            source_path.write_bytes(b"source-reference")
            prepared_path = Path(temp_dir) / "prepared-reference.png"
            prepared_path.write_bytes(b"resized-reference")
            expected_reference = prepared_path.read_bytes()
            with (
                patch.object(image_gen, "load_settings", return_value=settings),
                patch.object(image_gen, "project_dir", return_value=project_path),
                patch.object(
                    image_gen,
                    "_normalize_image_aspect_sync",
                    side_effect=lambda path, _aspect: path,
                ),
                patch.object(
                    image_gen,
                    "_prepare_reference_image_sync",
                    return_value=prepared_path,
                ),
                patch("app.services.image_gen.httpx.AsyncClient", return_value=client),
            ):
                await image_gen.generate_cloudflare_image(
                    prompt="A recurring character enters the tower",
                    project_id="test-project",
                    scene_id="scene-1",
                    reference_images=[source_path],
                )

        reference_upload = client.post.call_args.kwargs["files"]["input_image_0"]
        self.assertEqual(reference_upload[1], expected_reference)
        self.assertEqual(reference_upload[2], "image/png")
        self.assertFalse(prepared_path.exists())

    async def test_generate_image_reports_cloudflare_quota_errors(self) -> None:
        request = httpx.Request(
            "POST",
            "https://api.cloudflare.com/client/v4/accounts/example/ai/run/model",
        )
        client = self._client(
            httpx.Response(
                429,
                json={
                    "success": False,
                    "errors": [{"message": "Daily Neurons allowance exhausted"}],
                },
                request=request,
            )
        )
        settings = SimpleNamespace(
            image_generation=ImageGenerationSettings(
                account_id="b" * 32,
                api_token="cloudflare-test-token",
            )
        )

        with (
            patch.object(image_gen, "load_settings", return_value=settings),
            patch("app.services.image_gen.httpx.AsyncClient", return_value=client),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "HTTP 429.*Daily Neurons allowance exhausted",
            ):
                await image_gen.generate_cloudflare_image("A mountain")

    async def test_generate_image_requires_cloudflare_credentials(self) -> None:
        settings = SimpleNamespace(
            image_generation=ImageGenerationSettings()
        )
        with (
            patch.object(image_gen, "load_settings", return_value=settings),
            patch("app.services.image_gen.httpx.AsyncClient") as client,
        ):
            with self.assertRaisesRegex(ValueError, "Cloudflare Account ID and API token"):
                await image_gen.generate_cloudflare_image("A mountain")

        client.assert_not_called()

    async def test_cloudflare_status_verifies_token_without_image_generation(self) -> None:
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.__aexit__.return_value = False
        client.get.return_value = httpx.Response(
            200,
            json={"success": True, "result": {"status": "active"}},
            request=httpx.Request(
                "GET",
                "https://api.cloudflare.com/client/v4/user/tokens/verify",
            ),
        )
        settings = SimpleNamespace(
            image_generation=ImageGenerationSettings(
                account_id="c" * 32,
                api_token="cloudflare-test-token",
            )
        )

        with (
            patch.object(image_gen, "load_settings", return_value=settings),
            patch("app.services.image_gen.httpx.AsyncClient", return_value=client),
        ):
            status = await image_gen.cloudflare_image_status()

        self.assertTrue(status["configured"])
        self.assertTrue(status["token_valid"])
        self.assertIn("Workers AI account permissions are checked", status["message"])
        client.get.assert_awaited_once_with(
            "https://api.cloudflare.com/client/v4/user/tokens/verify",
            headers={"Authorization": "Bearer cloudflare-test-token"},
        )
        client.post.assert_not_called()


class ImageSettingsMigrationTests(unittest.TestCase):
    def test_local_image_settings_migrate_to_cloudflare_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            original = {
                "openrouter": {"api_key": "test-openrouter", "model": "openrouter/free"},
                "image_generation": {
                    "provider": "directml",
                    "api_url": "http://127.0.0.1:8189",
                    "model": "Lykon/dreamshaper-8",
                    "api_key": "old-image-secret",
                },
            }
            path.write_text(json.dumps(original), encoding="utf-8")

            with patch("app.settings_store.SETTINGS_PATH", path):
                settings = load_settings()

            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(settings.image_generation.model, DEFAULT_CLOUDFLARE_IMAGE_MODEL)
            self.assertEqual(settings.image_generation.account_id, "")
            self.assertEqual(settings.image_generation.api_token, "")
            self.assertEqual(
                saved["image_generation"],
                {
                    "account_id": "",
                    "api_token": "",
                    "model": DEFAULT_CLOUDFLARE_IMAGE_MODEL,
                },
            )
            self.assertEqual(saved["openrouter"], original["openrouter"])

    def test_cloudflare_credentials_and_model_are_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            original = {
                "image_generation": {
                    "account_id": "d" * 32,
                    "api_token": "cloudflare-secret",
                    "model": "@cf/black-forest-labs/flux-2-klein-4b",
                }
            }
            path.write_text(json.dumps(original), encoding="utf-8")

            with patch("app.settings_store.SETTINGS_PATH", path):
                settings = load_settings()

            self.assertEqual(settings.image_generation.account_id, "d" * 32)
            self.assertEqual(settings.image_generation.api_token, "cloudflare-secret")
            self.assertEqual(
                settings.image_generation.model,
                "@cf/black-forest-labs/flux-2-klein-4b",
            )


class CloudflareSettingsApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_settings_response_masks_cloudflare_token(self) -> None:
        from app import main

        settings = AppSettings(
            image_generation=ImageGenerationSettings(
                account_id="e" * 32,
                api_token="cloudflare-secret",
            )
        )
        with patch.object(main, "load_settings", return_value=settings):
            response = await main.api_get_settings()

        image_settings = response["image_generation"]
        self.assertEqual(image_settings["account_id"], "e" * 32)
        self.assertTrue(image_settings["has_api_token"])
        self.assertEqual(image_settings["api_token_masked"], "clou...cret")
        self.assertNotIn("api_token", image_settings)

    async def test_settings_update_keeps_saved_cloudflare_token(self) -> None:
        from app import main

        current = AppSettings(
            image_generation=ImageGenerationSettings(
                account_id="f" * 32,
                api_token="cloudflare-secret",
            )
        )
        payload = AppSettings(
            image_generation=ImageGenerationSettings(
                account_id="f" * 32,
                api_token="__KEEP__",
            )
        )
        with (
            patch.object(main, "load_settings", return_value=current),
            patch.object(main, "save_settings") as save_settings,
            patch.object(main, "api_get_settings", new=AsyncMock(return_value={})),
        ):
            await main.api_save_settings(payload)

        saved = save_settings.call_args.args[0]
        self.assertEqual(saved.image_generation.api_token, "cloudflare-secret")


class ScheduleSceneCountMigrationTests(unittest.TestCase):
    def test_legacy_schedules_migrate_to_numbered_secret_billionaire_series(self) -> None:
        schedule = ScheduleRule.model_validate(
            {
                "id": "legacy-schedule",
                "name": "Legacy",
                "topics": ["A broad topic"],
                "scene_count": 4,
            }
        )

        self.assertNotIn("scene_count", schedule.model_dump())
        self.assertNotIn("name", schedule.model_dump())
        self.assertNotIn("topics", schedule.model_dump())
        self.assertEqual(schedule.series_topic, "Secret Billionaire")
        self.assertEqual(schedule.episode_number, 1)
        self.assertEqual(schedule.aspect_ratio, "9:16")
        self.assertEqual(schedule.voice, "en-AU-WilliamMultilingualNeural")
        self.assertEqual([character.id for character in schedule.characters], ["elias", "mara", "victor"])
        self.assertEqual(schedule.characters[0].voice, "en-AU-WilliamMultilingualNeural")
        self.assertEqual(schedule.characters[1].voice, "en-US-AriaNeural")
        self.assertEqual(schedule.characters[2].voice, "en-US-BrianNeural")
        self.assertIn("Meridian Tower", schedule.environment)
        self.assertEqual(schedule.continuity_summary, "")
        self.assertNotIn("scene_count", ScheduleCreateRequest.model_fields)
        self.assertNotIn("name", ScheduleCreateRequest.model_fields)
        self.assertNotIn("topics_text", ScheduleCreateRequest.model_fields)

    def test_video_and_voice_defaults_match_short_series(self) -> None:
        self.assertEqual(RenderSettings().aspect_ratio, "9:16")
        self.assertEqual(ImageGenerateRequest(prompt="portrait").aspect_ratio, "9:16")
        self.assertEqual(SimpleGenerateRequest(
            scenes_text="scene",
            narration_text="narration",
        ).aspect_ratio, "9:16")
        self.assertEqual(OneShotDocumentaryRequest(scenes=[{
            "narration": "narration",
            "image_prompt": "portrait scene",
        }]).voice, "en-AU-WilliamMultilingualNeural")
        self.assertEqual(TTSGenerateRequest(text="Hello").voice, "en-AU-WilliamMultilingualNeural")
        self.assertEqual(ScheduleCreateRequest().voice, "en-AU-WilliamMultilingualNeural")
        self.assertEqual(len(ScheduleCreateRequest().characters), 3)
        self.assertTrue(ScheduleCreateRequest().post_to_facebook)
        self.assertTrue(ScheduleCreateRequest().post_to_youtube)


class ScheduleEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_schedule_uses_numbered_series_without_name_or_topic_queue(self) -> None:
        from app import main

        with (
            patch.object(main, "load_schedules", return_value=[]),
            patch.object(main, "save_schedules") as save_schedules,
        ):
            schedule = await main.api_create_schedule(ScheduleCreateRequest())

        self.assertEqual(schedule["series_topic"], "Secret Billionaire")
        self.assertEqual(schedule["episode_number"], 1)
        self.assertEqual(schedule["aspect_ratio"], "9:16")
        self.assertEqual(schedule["voice"], "en-AU-WilliamMultilingualNeural")
        self.assertTrue(schedule["post_to_facebook"])
        self.assertTrue(schedule["post_to_youtube"])
        self.assertEqual([character["id"] for character in schedule["characters"]], ["elias", "mara", "victor"])
        self.assertIn("Meridian Tower", schedule["environment"])
        self.assertNotIn("name", schedule)
        self.assertNotIn("topics", schedule)
        save_schedules.assert_called_once()

    async def test_schedule_creation_persists_custom_cast_setting_and_voice_choices(self) -> None:
        from app import main

        characters = default_secret_billionaire_characters()
        characters[0].voice = "en-US-BrianNeural"
        request = ScheduleCreateRequest(
            environment="A glass penthouse above Sydney Harbour.",
            characters=characters,
        )
        with (
            patch.object(main, "load_schedules", return_value=[]),
            patch.object(main, "save_schedules"),
        ):
            schedule = await main.api_create_schedule(request)

        self.assertEqual(schedule["environment"], "A glass penthouse above Sydney Harbour.")
        self.assertEqual(schedule["characters"][0]["voice"], "en-US-BrianNeural")

    async def test_script_endpoint_passes_episode_number(self) -> None:
        from app import main

        generate_script = AsyncMock(return_value={"title": "Episode 5"})
        with patch.object(main, "generate_documentary_script", generate_script):
            result = await main.api_openrouter_generate_script(
                ScriptGenerateRequest(topic="Secret Billionaire", episode_number=5)
            )

        self.assertEqual(result["title"], "Episode 5")
        generate_script.assert_awaited_once()
        self.assertEqual(generate_script.call_args.kwargs["episode_number"], 5)


class SchedulerCharacterVoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_scheduler_uses_character_voices_and_persists_continuity(self) -> None:
        from app.services import scheduler

        characters = default_secret_billionaire_characters()
        speaker_ids = ["mara", "elias", "victor", "mara"]
        script = {
            "title": "The Vault Opens",
            "description": "A hidden truth surfaces. #SecretBillionaire #Drama #Shorts",
            "tags": ["Secret Billionaire"],
            "continuity_summary": "Mara has the key; Elias remains undercover; Victor heard the elevator open.",
            "scenes": [
                {
                    "image_prompt": f"Scene {index} in Meridian Tower",
                    "narration": f"Line spoken by {speaker_id}.",
                    "speaker_id": speaker_id,
                    "speaker_name": speaker_id.title(),
                    "character_ids": [speaker_id],
                }
                for index, speaker_id in enumerate(speaker_ids, start=1)
            ],
        }
        rule = ScheduleRule(
            id="voice-routing-test",
            characters=characters,
            environment="The same rain-soaked Meridian Tower.",
            continuity_summary="Episode one ended at the locked elevator.",
            schedule_type="once",
        )
        expected_voices = {character.id: character.voice for character in characters}
        tts_result = {
            "audio_path": "voice.mp3",
            "audio_url": "/voice.mp3",
            "vtt_path": "voice.vtt",
            "duration_sec": 6.0,
            "subtitles": [],
        }

        async def render_image(**_kwargs):
            return {"image_path": "image.png", "image_url": "/image.png"}

        async def render_voice(**_kwargs):
            return tts_result

        def render_video(job_id, project, *_args):
            job = scheduler.RENDER_JOBS[job_id]
            job.status = "completed"
            job.progress = 100
            job.video_url = f"/projects/{project.id}/renders/final.mp4"

        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(scheduler, "load_schedules", return_value=[rule]),
                patch.object(scheduler, "save_schedules"),
                patch.object(scheduler, "_set_schedule_progress"),
                patch.object(
                    scheduler,
                    "_ensure_series_reference_image",
                    new=AsyncMock(return_value=Path(temp_dir) / "series-reference.png"),
                ),
                patch.object(
                    scheduler,
                    "generate_documentary_script",
                    new=AsyncMock(return_value=script),
                ) as generate_script,
                patch.object(
                    scheduler,
                    "generate_cloudflare_image",
                    new=AsyncMock(side_effect=render_image),
                ) as generate_image,
                patch.object(
                    scheduler,
                    "generate_edge_tts",
                    new=AsyncMock(side_effect=render_voice),
                ) as generate_tts,
                patch.object(scheduler, "save_project") as save_project,
                patch.object(scheduler, "project_dir", return_value=Path(temp_dir)),
                patch.object(scheduler, "_render_project_sync", side_effect=render_video),
                patch.object(scheduler, "raise_alert"),
            ):
                result = await scheduler.execute_schedule_rule(rule.id)

        self.assertEqual(
            [call.kwargs["voice"] for call in generate_tts.call_args_list],
            [expected_voices[speaker_id] for speaker_id in speaker_ids],
        )
        self.assertTrue(
            all(call.kwargs["reference_images"] for call in generate_image.call_args_list)
        )
        self.assertEqual(
            generate_script.call_args.kwargs["continuity_summary"],
            "Episode one ended at the locked elevator.",
        )
        self.assertEqual(generate_script.call_args.kwargs["environment"], rule.environment)
        self.assertEqual(generate_script.call_args.kwargs["characters"], rule.characters)
        self.assertEqual(result["episode_number"], 2)
        self.assertEqual(result["continuity_summary"], script["continuity_summary"])
        self.assertEqual(result["last_status"], "completed")
        project = save_project.call_args.args[0]
        self.assertEqual(
            [scene.speaker_voice for scene in project.scenes],
            [expected_voices[speaker_id] for speaker_id in speaker_ids],
        )

    async def test_reference_image_is_reused_until_cast_or_setting_changes(self) -> None:
        from app.services import scheduler

        rule = ScheduleRule(id="reference-cache-test")

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)

            def get_project_dir(project_id):
                project_path = root / project_id
                (project_path / "assets").mkdir(parents=True, exist_ok=True)
                return project_path

            async def render_reference(project_id, scene_id, **_kwargs):
                image_path = get_project_dir(project_id) / "assets" / f"{scene_id}-generated.png"
                image_path.write_bytes(b"reference")
                return {"image_path": str(image_path)}

            with (
                patch.object(scheduler, "project_dir", side_effect=get_project_dir),
                patch.object(
                    scheduler,
                    "generate_cloudflare_image",
                    new=AsyncMock(side_effect=render_reference),
                ) as generate_reference,
                patch.object(scheduler, "_set_schedule_progress"),
            ):
                first_reference = await scheduler._ensure_series_reference_image(rule)
                second_reference = await scheduler._ensure_series_reference_image(rule)
                rule.environment = "A newly defined recurring location."
                updated_reference = await scheduler._ensure_series_reference_image(rule)
                reference_exists = updated_reference.is_file()

        self.assertEqual(first_reference, second_reference)
        self.assertEqual(first_reference, updated_reference)
        self.assertTrue(reference_exists)
        self.assertEqual(generate_reference.await_count, 2)


class DocumentaryScriptCoverageTests(unittest.IsolatedAsyncioTestCase):
    async def test_script_defaults_to_four_scene_30_second_secret_billionaire_episode(self) -> None:
        from app.services import openrouter_service

        characters = default_secret_billionaire_characters()
        speaker_ids = ["elias", "mara", "victor", "elias"]
        scenes = [
            {
                "image_prompt": f"Cinematic fictional scene {index}",
                "narration": narration,
                "speaker_id": speaker_ids[index - 1],
                "character_ids": [speaker_ids[index - 1]],
            }
            for index, narration in enumerate(
                [
                    "Look closer: the janitor secretly owns this entire tower, and tonight the board discovers his name.",
                    "For years, he repaired their offices while buying every company that profited from their cruel decisions.",
                    "His hidden investment exposes the CEO's crime, but the evidence vanishes just before the vote begins.",
                    "At midnight, an unknown caller says the real billionaire is still inside the building watching him.",
                ],
                start=1,
            )
        ]
        response = httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "title": "The Hidden Fortune",
                                    "scenes": scenes,
                                    "continuity_summary": (
                                        "Elias remains undercover; Mara has the brass key; Victor suspects "
                                        "the janitor is the missing founder. The elevator opened by itself."
                                    ),
                                }
                            )
                        }
                    }
                ]
            },
            request=httpx.Request(
                "POST",
                "https://openrouter.ai/api/v1/chat/completions",
            ),
        )
        mock_client = AsyncMock()
        mock_client.__aenter__.return_value = mock_client
        mock_client.__aexit__.return_value = False
        mock_client.post.return_value = response
        settings = SimpleNamespace(
            openrouter=SimpleNamespace(
                api_key="test-key",
                model="openrouter/free",
                low_rate_limit_threshold=5,
            )
        )

        with (
            patch.object(openrouter_service, "load_settings", return_value=settings),
            patch.object(
                openrouter_service,
                "fetch_live_free_models",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "app.services.openrouter_service.httpx.AsyncClient",
                return_value=mock_client,
            ),
        ):
            result = await openrouter_service.generate_documentary_script(
                topic="Secret Billionaire",
                episode_number=3,
                environment="The same rain-soaked Meridian Tower.",
                characters=characters,
                continuity_summary="Episode 2 ended as the elevator opened by itself.",
                reference_image_available=True,
            )

        self.assertEqual(len(result["scenes"]), 4)
        self.assertEqual(len(result["narration_text"].split()), 64)
        self.assertEqual(result["scenes"][1]["speaker_voice"], "en-US-AriaNeural")
        self.assertIn("Use reference image 0", result["scenes"][0]["image_prompt"])
        self.assertIn("elevator opened by itself", result["continuity_summary"])
        messages = mock_client.post.call_args.kwargs["json"]["messages"]
        system_prompt = messages[0]["content"]
        user_prompt = messages[1]["content"]
        self.assertIn("serialized, fictional Secret Billionaire short-video story", system_prompt)
        self.assertIn("30-second finished video", system_prompt)
        self.assertIn("64-68 spoken words total", system_prompt)
        self.assertIn("first spoken line must hook immediately", system_prompt)
        self.assertIn("unresolved cliffhanger", system_prompt)
        self.assertIn("exactly 4 scenes", user_prompt)
        self.assertIn("Episode number: 3", user_prompt)
        self.assertIn("Secret Billionaire", user_prompt)
        self.assertIn("Mara Chen", user_prompt)
        self.assertIn("Episode 2 ended as the elevator opened by itself", user_prompt)

    async def test_script_requires_exact_count_of_complete_scenes(self) -> None:
        from app.services import openrouter_service

        response = httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "title": "The Hidden Ocean",
                                    "scenes": [
                                        {
                                            "image_prompt": "A deep-sea research vessel",
                                            "narration": "Scientists begin their descent.",
                                            "speaker_id": "elias",
                                            "character_ids": ["elias"],
                                        }
                                    ],
                                }
                            )
                        }
                    }
                ]
            },
            request=httpx.Request(
                "POST",
                "https://openrouter.ai/api/v1/chat/completions",
            ),
        )
        mock_client = AsyncMock()
        mock_client.__aenter__.return_value = mock_client
        mock_client.__aexit__.return_value = False
        mock_client.post.return_value = response
        settings = SimpleNamespace(
            openrouter=SimpleNamespace(
                api_key="test-key",
                model="openrouter/free",
                low_rate_limit_threshold=5,
            )
        )

        with (
            patch.object(openrouter_service, "load_settings", return_value=settings),
            patch.object(
                openrouter_service,
                "fetch_live_free_models",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "app.services.openrouter_service.httpx.AsyncClient",
                return_value=mock_client,
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "returned 1 complete scenes; expected 2",
            ):
                await openrouter_service.generate_documentary_script(
                    topic="How deep-sea creatures survive",
                    scene_count=2,
                )


if __name__ == "__main__":
    unittest.main()
