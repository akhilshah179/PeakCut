<div align="center">

# 🎬 PeakCut

**AI-Powered Vertical Video & Stream Clipping Engine**

*Turn long videos and live streams into viral short-form clips for YouTube Shorts, Instagram Reels, and TikTok — completely automated, locally processed, and private.*

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![FFmpeg](https://img.shields.io/badge/FFmpeg-6.0%2B-007808?logo=ffmpeg&logoColor=white)](https://ffmpeg.org/)
[![Whisper](https://img.shields.io/badge/Speech%20AI-Faster--Whisper-orange)](https://github.com/SYSTRAN/faster-whisper)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey)]()
[![License](https://img.shields.io/badge/License-MIT-green.svg)]()

[Features](#-key-features) •
[Architecture](#-pipeline--architecture) •
[Quick Start](#-quick-start) •
[AI Providers](#-supported-ai-providers) •
[Social Auto-Posting](#-social-media-integrations) •
[Screenshots](#-interface-preview) •
[Developer Guide](#-developer-guide)

---

</div>

<p align="center">
  <img src="docs/screenshots/home.png" alt="PeakCut Dashboard" width="850">
</p>

## 🌟 Overview

**PeakCut** is an intelligent, privacy-first local media automation suite designed for content creators, stream editors, and social media managers. It ingests long-form videos (YouTube, Twitch, Kick, or local files), extracts audio, transcribes speech with word-level timestamps, leverages LLMs to identify the most engaging moments with virality scores, and renders captioned 9:16 vertical clips ready for publishing.

All processing, database management, and secret encryption happens **locally on your machine** — eliminating expensive third-party clipping subscription fees.

---

## ⚡ Key Features

- **Multi-Source Ingestion**:
  - Paste links directly from **YouTube**, **Twitch**, or **Kick**.
  - Drag-and-drop or chunk-upload raw video files of any size.
- **Smart Clip Discovery**:
  - **AI Highlight Detection**: Evaluates transcripts using modern LLMs (Gemini, OpenAI, Claude, Groq, Ollama) to identify hooks, funny moments, and engaging stories.
  - **Zero-Key Fallback**: Automatically falls back to audio energy/loudness peak detection if no AI key is provided.
- **24/7 Creator Workspaces & Live Stream Auto-Recording**:
  - Assign streamers dedicated workspaces.
  - Real-time live status monitoring (Twitch GraphQL, Kick API, YouTube Live).
  - Segment-based rolling recording and real-time clipping while streams are ongoing.
- **Dynamic Captions & Video Rendering**:
  - Animated, word-by-word synchronized captions with custom styling and hook text.
  - Hardware-accelerated rendering using **NVIDIA (NVENC)**, **Intel (Quick Sync)**, or **AMD (AMF)** with libx264 CPU fallback.
  - Built-in clip editor to trim boundaries, rewrite subtitles, and modify layouts.
- **Automated Social Publishing & Scheduling**:
  - Native OAuth integrations with **YouTube Data API v3**, **Instagram Graph API (Reels)**, and **TikTok Content Posting API**.
  - Intelligent queueing, scheduled release cadences, rate limit guards, and automated hourly analytics tracking.
- **Bank-Grade Secret Security**:
  - Credentials and API keys are stored in encrypted user vaults (`DPAPI` on Windows) — never committed to Git or exposed in plaintext.

---

## 🏗 Pipeline & Architecture

```
                      ┌──────────────────────────────────────┐
                      │    Input: URL / Upload / Stream      │
                      └──────────────────┬───────────────────┘
                                         │
                         [ Audio-First Stream Isolation ]
                                         │
                                         ▼
                     ┌───────────────────────────────────────┐
                     │          Speech Transcription         │
                     │  (YouTube Subs → Groq API → Whisper)  │
                     └──────────────────┬────────────────────┘
                                         │
                                         ▼
                     ┌───────────────────────────────────────┐
                     │          Moment Intelligence          │
                     │  (LLM Prompting / Audio Peak Analysis) │
                     └──────────────────┬────────────────────┘
                                         │
                                         ▼
                     ┌───────────────────────────────────────┐
                     │     Vertical Transformation (9:16)    │
                     │   (Hardware-Accelerated Render Engine)│
                     └──────────────────┬────────────────────┘
                                         │
                                         ▼
                     ┌───────────────────────────────────────┐
                     │     Automated Multi-Platform Post     │
                     │       (YouTube / Reels / TikTok)      │
                     └───────────────────────────────────────┘
```

---

## 📸 Interface Preview

<div align="center">

| Creator Studio & Streams | AI Usage & Token Tracking |
|:---:|:---:|
| <img src="docs/screenshots/creator.png" width="420" alt="Creator Studio"> | <img src="docs/screenshots/ai-usage.png" width="420" alt="AI Usage"> |

| Media Library & Clip Inspector | Connected Social Platforms |
|:---:|:---:|
| <img src="docs/screenshots/all-videos.png" width="420" alt="Media Library"> | <img src="docs/screenshots/settings-connected-apps.png" width="420" alt="Connected Apps"> |

</div>

---

## 🚀 Quick Start

### 1. Prerequisites

- **Python 3.10+**: Download from [python.org](https://www.python.org/downloads/) *(ensure "Add python.exe to PATH" is checked)*.
- **FFmpeg**: Required for media encoding and clipping.
  - **Windows**: `winget install ffmpeg` or `choco install ffmpeg`
  - **macOS**: `brew install ffmpeg`
  - **Linux (Ubuntu/Debian)**: `sudo apt update && sudo apt install ffmpeg`

### 2. Installation

Clone the repository and install the dependencies:

```bash
git clone https://github.com/akhilshah179/PeakCut.git
cd PeakCut
```

**Windows Users**:
Double-click `install.bat` (or execute manually):
```cmd
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if not exist ".env" copy ".env.example" ".env"
```

**Linux / macOS Users**:
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
```

### 3. Launching PeakCut

**Windows**:
Double-click `run.bat` or run:
```cmd
python -m app.server --open
```

**Linux / macOS**:
```bash
python3 -m app.server --open
```

Open your browser at **[http://127.0.0.1:8765](http://127.0.0.1:8765)**.

> **Port Conflict?** If port `8765` is occupied, specify an alternative port in your `.env` file:
> ```ini
> PEAKCUT_PORT=8766
> ```

---

## 🤖 Supported AI Providers

Configure your preferred LLM provider in **Settings → AI** to enable contextual highlight extraction:

| Provider | Model Recommendations | Where to obtain API Key |
|---|---|---|
| **Google Gemini** | `gemini-3.5-flash`, `gemini-3.5-flash-lite` | [Google AI Studio](https://aistudio.google.com/apikey) *(Free Tier available)* |
| **OpenAI** | `gpt-4.1-mini`, `gpt-4.1` | [OpenAI Platform](https://platform.openai.com/api-keys) |
| **Anthropic Claude** | `claude-3-7-sonnet`, `claude-3-5-haiku` | [Anthropic Console](https://console.anthropic.com/settings/keys) |
| **Groq** | `llama-3.3-70b-versatile` | [Groq Console](https://console.groq.com/keys) *(Ultra-fast inference)* |
| **OpenRouter** | Any OpenRouter model ID | [OpenRouter Keys](https://openrouter.ai/keys) |
| **Ollama (Local)** | `llama3.1`, `mistral`, `qwen2.5` | Run locally via `ollama run llama3.1` (no key required) |
| **Custom OpenAI-Compatible** | LM Studio, vLLM, LocalAI | Enter your server's endpoint (e.g. `http://localhost:1234/v1`) |

*Fallback models can be configured as comma-separated values (e.g., `gemini-3.5-flash, gemini-3.5-flash-lite`).*

---

## 📱 Social Media Integrations

PeakCut provides direct-to-platform publishing through official platform APIs. Configure your developer credentials in `.env`:

### YouTube Data API v3
1. Create a project in [Google Cloud Console](https://console.cloud.google.com/).
2. Enable **YouTube Data API v3** under **APIs & Services**.
3. Create OAuth 2.0 Credentials (Web Application) with the authorized redirect URI:
   `http://127.0.0.1:8765/api/oauth/youtube/callback`
4. Set `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET` in `.env`.

### Instagram Graph API (Reels)
1. Register a Meta Developer App at [Meta for Developers](https://developers.facebook.com/).
2. Set up **Instagram API with Instagram Login** for a professional/creator Instagram account.
3. Set `INSTAGRAM_APP_ID` and `INSTAGRAM_APP_SECRET` in `.env`.
4. Connect via OAuth callback or by pasting a generated Long-Lived User Access Token in Settings.

### TikTok Content Posting API
1. Create an application on [TikTok for Developers](https://developers.tiktok.com/).
2. Enable **Login Kit** and **Content Posting API** (Direct Post).
3. Set `TIKTOK_CLIENT_KEY` and `TIKTOK_CLIENT_SECRET` in `.env`.

---

## 💻 Standalone CLI Tool

For headless environments or quick cuts without the web server, use the command-line utility:

```bash
# Clip a local file
python clipper.py "C:\path\to\video.mp4"

# Clip an online video
python clipper.py "https://www.youtube.com/watch?v=VIDEO_ID"
```

CLI options can be configured via `settings.txt` or passed interactively.

---

## 🛠 Tech Stack

| Layer | Technologies |
|---|---|
| **Backend & API** | FastAPI, Uvicorn, Starlette, Pydantic, SQLite, SQLAlchemy |
| **Media Processing** | FFmpeg, FFprobe, yt-dlp, faster-whisper, NumPy |
| **AI & NLP** | Google Gemini SDK, OpenAI API, Anthropic SDK, Groq, Ollama |
| **Frontend UI** | HTML5, Modern Vanilla JS, CSS3 Design System, WebSockets/SSE |
| **Testing** | Pytest, Pytest-Asyncio, HTTPX |

---

## 🧪 Developer Guide & Testing

PeakCut includes a test suite covering the API layer, job queuing, gentle rate-limiting, and the end-to-end media pipeline.

```bash
# Install development dependencies
pip install -r requirements-dev.txt

# Run fast unit and integration tests (~15s)
pytest -m "not slow"

# Run complete test suite (includes live FFmpeg & Whisper tests)
pytest
```

Tests run in isolated temporary environments and never modify your production database or secrets.

---

## 🔒 Security & Privacy

- **Local Storage**: All media libraries, databases, and logs remain strictly on your local filesystem.
- **Zero Secret Exposure**: User secrets and OAuth tokens are protected with OS-level DPAPI encryption and are excluded from Git via `.gitignore`.
- **Sandbox Isolation**: Background loops and external downloads are isolated and rate-paced to prevent platform bot flags.

---

## 📄 License

This project is licensed under the [MIT License](LICENSE).
