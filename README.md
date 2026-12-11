# just.a.bot

A personal Telegram userbot based on [Levo's Userbot-by-levo](https://github.com/Levonew-LVR/Userbot-by-levo), copied with permission from the original author. This repository starts from the upstream source and is developed independently.

## Current features

- Download media from a replied-to message or supported Telegram message links.
- Batch media downloads.
- Split a replied-to video into independently playable clips using `.split <minutes>` (for example, `.split 10` creates clips of about 10 minutes each).
- Compress videos using FFmpeg.
- Copy/forward supported messages.
- Progress updates and operation cancellation.
- Chat utilities: delete, save, pin and unpin.
- User/chat information, ping and system status.
- Inspect replied-to Telegram messages with `.info` (sender, chat, message IDs, basic media metadata, text/caption statistics, and visible links). `.info [@user]` still shows user information when used without a reply; replying to a message makes `.info` inspect that message.
- Show only the replied-to media file size in MB with `.size`.
- Inspect advanced video/audio metadata with `.ffprobe` (FFprobe must be installed). The video is downloaded temporarily and deleted after inspection.
- Online message translation using MyMemory (`.translate` for English, `.translate ru` for Russian). Source language is detected locally with the lightweight `langdetect` package; translation itself is online only.
- Translation sends replied text or captions to MyMemory. Each request is kept below the provider's 500-byte input limit. Long messages are split into sequential requests. MyMemory has a limited free daily quota; translation may stop when that quota is exhausted. No media is downloaded and no OCR is performed.
- Text-to-speech.
- Optional automatic media copying from configured chats.

**Video splitting notes:** Splitting uses FFmpeg stream copy, so it does not re-encode or intentionally reduce video/audio quality. Clip boundaries follow keyframes and may not land on the exact requested second. Some source codecs cannot be muxed into MP4 without re-encoding; in that case the command reports an error rather than silently lowering quality. FFmpeg and FFprobe must be installed on the hosting environment.

**Important:** Telegram may restrict access to protected content. This project does not bypass Telegram's content-protection restrictions; commands can fail when Telegram does not permit an operation.

## Setup

1. Install Python.
2. Install FFmpeg and FFprobe on the host.
3. Install Python dependencies: `pip install -r requirements.txt`
4. Copy `.env.example` to `.env` and fill in your own Telegram API credentials.
5. Generate a session string with `python session.py`.
6. Put the generated session string in `.env`, then start with `python main.py`.

Never commit `.env`, `session_string.txt`, or any Telegram session file. A session string grants access to your Telegram account.

## Configuration

- `API_ID` and `API_HASH`: your Telegram application credentials.
- `SESSION_STRING`: your private user session string.
- `CMD_PREFIX`: command prefix (default: `.`).
- `MAX_DL_SIZE_GB`: maximum download size in GB (default: `4`).
- `AUTO_COPY_SOURCE_CHAT_IDS`: optional comma-separated source chat IDs for automatic media copying.
- `AUTO_COPY_DEST_CHAT_ID`: destination chat ID for automatic media copying; leave both unset to keep it inactive.

### Instagram photo downloads

Instagram photo posts can reject anonymous requests. To enable authenticated fallback, set `INSTAGRAM_COOKIES` in the hosting environment to the complete contents of a Netscape-format `cookies.txt` exported from a browser where you are logged in to Instagram. Alternatively, set `INSTAGRAM_COOKIES_FILE` to the path of a cookies file already present on the host. Restart the bot after changing either variable.

Treat these cookies like a password: do not commit them to GitHub, put them in source code, or send them in Telegram/chat. Cookies can expire and may need to be refreshed. This does not bypass private-account permissions; the logged-in account must already be allowed to view the post.

## Attribution

See `ATTRIBUTION.md` for the upstream project and permission note.


### AI provider manager

The text-only `.ai` command uses a lightweight asynchronous provider manager. It tries configured providers in `AI_PROVIDER_ORDER` and automatically falls back on quota, timeout, connection and server errors. Missing API keys are skipped. Provider health/cooldowns and usage counters are held in RAM.

Supported adapters:
- Groq (OpenAI-compatible chat completions)
- Google Gemini (native generateContent)
- Cloudflare Workers AI (OpenAI-compatible endpoint)
- SambaNova (OpenAI-compatible endpoint)
- OpenRouter (OpenAI-compatible endpoint)

Set only the API keys you have in the hosting environment. For Cloudflare, both `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` are required. Models and provider order are configurable in `.env`; see `.env.example`.

Conversation history is isolated by Telegram chat, keeps the last six messages in RAM, and is cleared when the process restarts. Use `.ai reset` to clear the current chat's history and `.ai status` to inspect configured providers and in-memory health counters. Use `.ai providers` for the provider list, `.ai use groq` or `.ai use gemini` to pin this chat to one provider, and `.ai use auto` to restore automatic fallback. Manual mode does not fall back to another provider.

The existing Gemini media-analysis path and Gemini web-search and URL-context tools are retained. Those advanced tools still require `GEMINI_API_KEY`. Media requests are not yet routed through provider fallback. The `.ai` system prompt loads the repository-maintained `AI_COMMAND_KNOWLEDGE.md` reference so every configured provider can explain the implemented commands, their syntax, requirements, limitations and examples. `.ai` is documentation and troubleshooting only: command execution/tool dispatch is disabled.

No provider API key is committed to the repository. Free-tier quotas and production permissions are controlled by each provider and can change; configure only providers whose current terms allow your intended use.
