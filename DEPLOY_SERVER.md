# Deploying Doczen on Your Server

For Namecheap cPanel/Passenger setup and its shared-hosting limitations, see [DEPLOY_NAMECHEAP.md](./DEPLOY_NAMECHEAP.md).

## 1. What to Zip & Upload
When zipping `C:\New folder` for a server, **exclude `.venv/`, `projects/`, and `data/`** (`.venv` is Windows-specific and large; the server will create its own environment cleanly).

Include:
- `app/`
- `static/`
- `requirements.txt`
- `start_doczen.sh` (Linux server) / `start_doczen.bat` (Windows server)
- `Dockerfile` & `.dockerignore` (if using Docker)

---

## 2. Option A — Linux VPS (Ubuntu / Debian)
After extracting the zip on your server:

```bash
sudo apt update && sudo apt install -y python3 python3-venv ffmpeg
chmod +x start_doczen.sh

# Optional: protect your public server with a login password
export DOCZEN_PASSWORD="your-strong-password"

./start_doczen.sh
```

To keep it running in the background (so Auto-Pilot schedules run 24/7), run inside `tmux`/`screen` or create a `systemd` service:

```ini
# /etc/systemd/system/doczen.service
[Unit]
Description=Doczen AI Documentary Studio
After=network.target

[Service]
WorkingDirectory=/path/to/doczen
Environment="DOCZEN_PASSWORD=your-strong-password"
Environment="PORT=8000"
ExecStart=/path/to/doczen/.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
Restart=always

[Install]
WantedBy=multi-user.target
```

---

## 3. Option B — Docker / Coolify / Railway / Render
```bash
docker build -t doczen .
docker run -d -p 8000:8000 \
  -e DOCZEN_PASSWORD="your-strong-password" \
  -v $(pwd)/data:/app/data \
  -v $(pwd)/projects:/app/projects \
  --name doczen doczen
```

## Cloudflare Workers AI Image Generation
Doczen sends image-generation requests to the hosted [Cloudflare Workers AI](https://developers.cloudflare.com/workers-ai/) API. It uses [FLUX.2 Klein 9B](https://developers.cloudflare.com/workers-ai/models/flux-2-klein-9b/) by default; no local model runtime or downloaded weights are required.

1. In Cloudflare, copy your account ID and create an API token with the **Workers AI Read** permission.
2. In Doczen, open **API & Alerts → Cloudflare Workers AI Image Generation**, enter the account ID and token, and save. The token is stored in `data/settings.json`; keep that file private.
3. Click **Verify Cloudflare token**. This checks that the token is active; the first image request verifies its Workers AI account permissions.

Cloudflare's free Workers AI plan includes **10,000 Neurons per day shared across AI usage**. It is a daily allowance, not unlimited image generation; the image model and output dimensions determine how quickly it is used. See [Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/) for current rates. Doczen renders and edits video with FFmpeg on the machine running Doczen; only image generation is sent to Cloudflare.

On **Create Video**, enter a Secret Billionaire story seed (or keep the default) and press **Generate Short Video**. Doczen writes a fictional 30-second episode with four visual scenes, an immediate hook, and an unresolved cliffhanger. Portrait 9:16 and the Microsoft WilliamMultilingual Australian English voice are selected by default.

Auto-Pilot continues a serialized story: each schedule saves its cast, character appearance descriptions, recurring environment, episode number, and a continuity summary of established events and the latest cliffhanger. Pick a separate Edge TTS voice for every recurring character. On the first run, Doczen generates one cast-and-setting reference board and reuses it as a FLUX.2 Klein reference image for later scenes and episodes; changing the cast or environment refreshes that board. This improves visual identity consistency, though generated images can still vary. The reference board uses one additional Workers AI image from the account's daily free allowance; image generation is free-to-start, not unlimited.

Voiceovers use the online Edge TTS service. Doczen serializes synthesis requests and retries once when the service closes a connection before sending audio. Persistent close-code 1006 errors can indicate service throttling or network/IP blocking; try again later or select another voice or network.

Auto-Pilot uses the configured Cloudflare Workers AI account for each scheduled image. If the account reaches its plan or model limits, Doczen reports the generation failure.
