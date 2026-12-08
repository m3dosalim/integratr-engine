<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-light.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/logo.png">
    <img src="assets/logo.png" alt="integratr" width="320">
  </picture>
</p>

Integratr is a self-hosted AI backend. Your app is the screen. Integratr is the door behind it.

The Engine is built once. It gives every feature the same three things: one way to reach many AI models, a budget that can stop a call, and a log of what was spent. Features are Pipes. Chat, Agent, Image, Voice, and Search are Pipes. A custom Pipe uses the same plug.

LiteLLM does the model calls, the budgets, and the spend log. This repository is the thin shell in front of it: the plug a Pipe registers with.

## This repo

The Engine shell and core Pipes (`chat`, `agent`, `voice`, `image`) are included. The Agent pipe supports single-tool-per-turn execution, multimodal vision, scoped Knowledge, custom REST APIs, MCP servers, connected apps, and workspace file generation (`.pdf`, `.docx`, `.xlsx`, `.html`, code, and text).

A Pipe never receives a provider key. It receives one virtual key, a model list, and a budget. Model calls go to the Engine. The Engine talks to LiteLLM.

Five names are allowed:

- `chat-default`
- `image-default`
- `embed-default`
- `speech-default`
- `transcribe-default`

You choose the real model behind each name, including DeepSeek or Moonshot. A Pipe only says the name.

## Run

Copy `.env.example` to `.env` and fill in the keys.

```bash
docker compose up --build
```

The proxy listens on port `4000`. The shell listens on port `4100`. Postgres is required. Budgets do not work without it.

## A Pipe joins in this order

1. An admin creates a one-time install token.
2. The Pipe calls `POST /pipes/register` and receives the Engine URL and a key, once.
3. The Pipe calls `POST /pipes/ready` with that key and its `/health` address.
4. The shell polls health and stores `ok`, `inactive`, `degraded`, or `unreachable`.
5. Disable tells the Pipe to stop. Remove revokes the key first, then deletes the record.
6. Spend is read from LiteLLM by `pipeId` and `requestId`.

`ENGINE_GUIDE.md` walks through the code in that same order.
