from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from edge_tts.exceptions import ConnectionClosedBeforeAudio

from app.services import tts_service


class EdgeTtsRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_closed_connection_once_and_saves_audio(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            project_path = Path(temp_dir) / "project"
            assets_path = project_path / "assets"
            assets_path.mkdir(parents=True)
            attempts = 0

            class Communicate:
                def __init__(self, *_args: object, **_kwargs: object) -> None:
                    nonlocal attempts
                    attempts += 1
                    self.should_fail = attempts == 1

                async def stream(self):
                    if self.should_fail:
                        raise ConnectionClosedBeforeAudio(
                            "closed with code 1006",
                            close_code=1006,
                            received=("turn.start", "response"),
                        )
                    yield {"type": "audio", "data": b"audio-bytes"}

            with (
                patch.object(tts_service, "project_dir", return_value=project_path),
                patch.object(tts_service.edge_tts, "Communicate", Communicate),
                patch.object(tts_service, "probe_audio_duration", return_value=2.0),
                patch.object(
                    tts_service.asyncio,
                    "sleep",
                    new=AsyncMock(),
                ) as sleep,
            ):
                result = await tts_service.generate_edge_tts(
                    "A short narration.",
                    project_id="retry-test",
                    scene_id="scene-1",
                )

            self.assertEqual(attempts, 2)
            sleep.assert_awaited_once_with(10.0)
            self.assertEqual(Path(result["audio_path"]).read_bytes(), b"audio-bytes")
            self.assertTrue(Path(result["vtt_path"]).is_file())
            self.assertEqual(list(assets_path.glob("*.part.mp3")), [])

    async def test_reports_repeated_closures_and_removes_partial_audio(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            project_path = Path(temp_dir) / "project"
            assets_path = project_path / "assets"
            assets_path.mkdir(parents=True)

            class Communicate:
                def __init__(self, *_args: object, **_kwargs: object) -> None:
                    pass

                async def stream(self):
                    raise ConnectionClosedBeforeAudio(
                        "closed with code 1006",
                        close_code=1006,
                        received=("turn.start", "response"),
                    )
                    yield {}

            with (
                patch.object(tts_service, "project_dir", return_value=project_path),
                patch.object(tts_service.edge_tts, "Communicate", Communicate),
                patch.object(tts_service.asyncio, "sleep", new=AsyncMock()),
            ):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "Try again later or select another voice or network",
                ):
                    await tts_service.generate_edge_tts(
                        "A short narration.",
                        project_id="retry-test",
                        scene_id="scene-1",
                    )

            self.assertEqual(list(assets_path.iterdir()), [])
