# TrappistAI

**Multi-modal AI Generation Platform** powered by **Casper Blockchain**

Generate images, music, videos, 3D models and voice with AI, chat with AI, and launch your own token on Casper. Pay with CSPR (Casper Network native token).

---

## 🚀 Features

- **🎨 Image Generation**: FLUX.1-schnell (1024x1024) — **$0.01 USD**
- **✂️ Image Editing**: FLUX Kontext Dev (edit any photo with a prompt) — **$0.03 USD**
- **🎵 Music Creation**: HeartMuLa & MiniMax 2.5 HD — **$0.35 USD**
- **🎬 Video Generation**: ByteDance Seedance 1.5 Pro (text→video & image→video) — **$0.50-$1.00 USD**
- **📦 3D Models**: Hunyuan 3D & Tripo3D — **$0.50-$0.75 USD**
- **🎙 Text-to-Speech**: Edge TTS, FR/EN voices — **$0.005 USD**
- **✂️ Background Removal**: transparent PNG cut-outs (`/removebackground`) — **$0.015 USD**
- **🚀 Casper Token Launcher**: create a token on Casper (testnet or mainnet) from Telegram with `/createtoken`, powered by Ghostminter
- **🤖 Telegram Bot**: all generation features + voice notes (/tts) + token creation (/createtoken, /network) + image editing (/editimage)
- **💬 AI Chat**: Groq LLM — **Free**
- **💰 CSPR Payments**: Automatic USD credit via blockchain (live CSPR/USD rate)
- **⚡ x402 Agent API**: AI agents pay per-call in CSPR or credit card (mainnet x402)

---

## 💎 Pricing

All prices are in **USD**. Payment methods:
1. **CSPR Transfer**: Send CSPR to receiver wallet → automatic USD credit (live CoinGecko rate)
2. **x402 Mainnet**: Web3 payments via Casper x402 protocol
3. **Future**: Credit card support

| Feature | 🌐 Website | 🤖 Telegram Bot | 🤝 Agent API (x402) |
|---|---|---|---|
| **Image** (FLUX) | $0.01 | $0.01 | $0.01 |
| **Image Edit** (FLUX Kontext) | — | $0.03 | $0.03 |
| **Text-to-Speech** (FR/EN voices) | $0.005 | $0.005 | $0.005 |
| **Background removal** | — | $0.015 | $0.015 |
| **LLM call** (GLM 4.7 Flash) | — | — | $0.005 |
| **Music** (HeartMuLa or MiniMax 2.5) | $0.35 | $0.35 | $0.35 |
| **3D Model** (no texture) | $0.50 | $0.50 | $0.50 |
| **3D Model** (with texture) | $0.75 | $0.75 | $0.75 |
| **Video 5s** (Seedance 1.5) | $0.50 | $0.50 | $0.50 |
| **Video 10s** (Seedance 1.5) | $1.00 | $1.00 | $1.00 |

- 🔊 Soundtrack always **included** on videos — no extra charge
- 🖼️→🎬 Image-to-video available at the same price
- 🤖 All payments processed instantly via blockchain
- 🎁 Failed generations are **automatically refunded**
- 💰 No subscription — pay-as-you-go, credits never expire

---

## 🏗️ Architecture

```
TrappistAI/
├── backend/          # FastAPI + Python
│   ├── main.py       # API endpoints
│   ├── cspr_listener.py  # WebSocket payment listener
│   ├── casper_webhook.py # Token creation notification (/api/webhook/token-created)
│   ├── db.py         # PostgreSQL operations
│   ├── wavespeed.py  # WaveSpeed.ai client
│   ├── schema.sql    # Database schema
│   └── bot/          # Telegram bot (@TrappistAI_bot)
│       ├── bot.py            # Commands: /image /music /video /3d /tts /createtoken ...
│       ├── casper_token.py   # Casper token creation helpers (Ghostminter API)
│       └── casper_handlers.py # /createtoken and /network conversation
├── frontend/         # React + Vite
│   └── src/
│       ├── App.jsx
│       ├── pages/    # Home, Generate, BuyCredits, Profile, X402, Blog ...
│       └── services/ # API client
└── docker-compose.yml
```

**Stack**:
- Backend: FastAPI, SQLAlchemy, WebSockets
- Frontend: React 18, Vite, TailwindCSS
- Database: PostgreSQL 14
- Payments: CSPR.cloud WebSocket + RPC verification

---

## 📦 Installation

### Prerequisites
- Python 3.10+
- Node.js 18+
- PostgreSQL 14+
- Casper Wallet extension

### 1. Clone Repository
```bash
git clone https://github.com/UnrealNFT/TrappistAI.git
cd TrappistAI
```

### 2. Backend Setup
```bash
cd backend

# Install dependencies
pip install -r requirements.txt

# Copy environment file
cp .env.example .env

# Edit .env with your credentials
# - DATABASE_URL
# - CSPR_CLOUD_KEY
# - WAVESPEED_API_KEY
# - RECEIVER_WALLET
# - RECEIVER_ACCOUNT_HASH
```

### 3. Database Setup
```bash
# Create database
createdb trappistai

# Apply schema
psql -U trappistai -d trappistai -f schema.sql
```

### 4. Frontend Setup
```bash
cd ../frontend

# Install dependencies
npm install

# Copy environment file
cp .env.example .env

# Edit .env with backend URL
```

### 5. Run Development Servers

**Backend**:
```bash
cd backend
python main.py
# -> http://localhost:8000
```

**Frontend**:
```bash
cd frontend
npm run dev
# -> http://localhost:5173
```

---

## 🐳 Docker Deployment

```bash
# Start all services
docker-compose up -d

# View logs
docker-compose logs -f

# Stop services
docker-compose down
```

Services:
- Backend: http://localhost:8000
- Frontend: http://localhost:5173
- PostgreSQL: localhost:5432

---

## 💰 Payment Systems

TrappistAI supports two complementary ways to buy credits:

1. **Direct CSPR transfer** — the user sends CSPR to `RECEIVER_WALLET`; a WebSocket listener detects the transfer on mainnet, verifies it via RPC, and credits the account automatically.
2. **x402 protocol payments** — programmable HTTP 402 payments for agent/API use.

### How Direct CSPR Payments Work
1. User sends CSPR to `RECEIVER_WALLET`
2. WebSocket listener detects transfer on mainnet
3. RPC verification fetches sender public key
4. Tokens credited automatically to user's account
5. Frontend refreshes balance

**Security**:
- Transaction hash uniqueness enforced (no double-spend)
- Mainnet-only (testnet blocked)
- All secrets in `.env` (never hardcoded)

---

## ⚡ x402 Agent API

AI agents can pay **per-call** in native CSPR (mainnet) — no account, no credits.
Every generation service is available:

### Pricing
The price is set in USD and converted to CSPR at request time using the live CSPR/USD rate. If CoinGecko is unavailable, the system automatically falls back to Kraken, CryptoCompare, or CoinMarketCap.

| Endpoint | USD price | Min CSPR | Delivery |
|---|---|---|---|
| `POST /api/v1/agent/generate/image` | $0.03 | 1.0 | synchronous (URL) |
| `POST /api/v1/agent/tts` | $0.01 | 1.0 | synchronous (base64 MP3) |
| `POST /api/v1/agent/generate/music` | $1.00 | 10.0 | job → `GET /api/jobs/{id}` |
| `POST /api/v1/agent/generate/video` | $1.50 | 15.0 | job → `GET /api/jobs/{id}` |
| `POST /api/v1/agent/generate/3d` | $2.00 | 20.0 | job → `GET /api/jobs/{id}` |
| `POST /api/v1/agent/remove-background` | $0.015 | 3.0 | synchronous (URL of a transparent PNG) |
| `POST /api/v1/agent/llm/chat` | $0.005 | 1.0 | synchronous (OpenAI-style message) |

Only an on-chain payment (`PAYMENT-SIGNATURE`) is accepted: the unsigned `X-PAYMENT-CHALLENGE` / `X-PAYMENT-PROOF` headers prove nothing and are refused with a 402. One payment transaction pays for exactly one call, even when sent several times at once; if the work fails the payment is released and the same transaction can be retried. The image URL of `3d` and `video` must be a public https URL.

**`remove-background`**: body `{"imageUrl": "https://…", "wallet": "<your public key>"}`. The image must be a public https URL (no IP address, no localhost). The answer holds the PNG `url`.

**`llm/chat`** (agents only, no free access): one GLM 4.7 Flash completion, `{"messages": [...], "tools": [...], "max_tokens": 1024, "wallet": "<your public key>"}`, answered as `{"message": {"role": "assistant", "content": …, "tool_calls": …}}`. The model is fixed; the request is bounded (60 messages, 40,000 characters in total tools included, 16 tools, 2,048 output tokens) so a call can never cost more than the price. If the model fails the payment is released: retry with the **same** transaction.

### Flow
1. **No payment proof** → the server returns `HTTP 402 Payment Required` with a `PAYMENT-REQUIRED` header.
2. **Client signs a native CSPR transfer** on Casper mainnet.
3. **Client resends the request** with the signed deploy in the `PAYMENT-SIGNATURE` header.
4. **Server verifies the signature**, settles the transfer on-chain, and runs the generation.
5. **Server returns `HTTP 200`** with the result and a `PAYMENT-RESPONSE` receipt header.

### Request example
```bash
# Step 1: get the 402 challenge
curl -i -X POST https://trappistai-backend.onrender.com/api/v1/agent/generate/image \
  -H "Content-Type: application/json" \
  -d '{"prompt":"a cyberpunk cat","wallet":"YOUR_WALLET_PUBKEY"}'

# Step 2: sign a CSPR transfer with your wallet, then resend with the proof
curl -X POST https://trappistai-backend.onrender.com/api/v1/agent/generate/image \
  -H "Content-Type: application/json" \
  -H "PAYMENT-SIGNATURE: BASE64_ENCODED_SIGNED_DEPLOY" \
  -d '{"prompt":"a cyberpunk cat","wallet":"YOUR_WALLET_PUBKEY"}'
```

### Environment variables
| Variable | Required | Description |
|---|---|---|
| `RECEIVER_WALLET` | yes | Public key that receives CSPR payments |
| `RECEIVER_ACCOUNT_HASH` | yes | Account hash of the receiver (without `account-hash-` prefix) |
| `CRYPTOCOMPARE_API_KEY` | no | Raises rate limits for CryptoCompare price fallback |
| `COINMARKETCAP_API_KEY` | no | Enables CoinMarketCap price fallback |
| `OPENROUTER_API_KEY` | for `llm/chat` | OpenRouter key used by `POST /api/v1/agent/llm/chat` (GLM 4.7 Flash); the endpoint answers 503 without it |

See [docs/API_AGENT_X402.md](docs/API_AGENT_X402.md) for the full agent x402 reference.

---

## 🚀 Casper Token Launcher

Anyone can launch a memecoin on **Casper** from the Telegram bot (**@TrappistAI_bot**), powered by **Ghostminter**. The token trades on a bonding curve and graduates to CSPR.trade once it has raised 100,000 CSPR. Supply is fixed at 1 billion with 9 decimals.

### Commands
- `/createtoken` — guided creation flow
- `/network` — choose **Casper testnet** (default) or **mainnet** for your tokens

### Flow
1. `/createtoken` then answer 6 questions: **name**, **symbol** (3-8 chars), **description** (10-280 chars), **project link** (`/skip` uses the bot's link), **logo** (a picture, required, uploaded to Ghostminter) and the **initial buy** in CSPR (minimum 1,000, `/skip` for 1,000).
2. The bot shows a review (network, supply, graduation target, initial buy, network fee of about 300 CSPR).
3. Tap **🚀 Sign & Create**: the mini app opens, you connect your Casper wallet (CSPR.click) and sign.
4. The backend waits for the transaction on-chain, looks the token up on Ghostminter and the bot sends you the result with the Ghostminter and CSPR.live links.

### How it is built
- `backend/bot/casper_token.py` and `backend/bot/casper_handlers.py` — conversation, validation, logo upload, review and mini app link.
- `backend/casper_webhook.py` — `POST /api/webhook/token-created`, called by the mini app after signing. It checks the Telegram `initData` signature with `BOT_TOKEN`, answers immediately and sends the Telegram notification from a background task.
- The **mini app** (React + Vite, hosted on Netlify) signs the transaction. It proxies `/api/gm/*` to the Ghostminter API (testnet or mainnet, from `?network=`) with Netlify redirects, and `/api/webhook/*` to this backend.

### Configuration
| Service | Variable | Description |
|---|---|---|
| Bot worker | `WEBAPP_URL` | URL of the mini app (default `https://appbot.netlify.app`) |
| Bot worker | `DEFAULT_NETWORK` | `testnet` (default) or `mainnet` |
| Bot worker | `GRADUATION_THRESHOLD_CSPR` | Graduation target, `100000` by default |
| Backend + bot | `BOT_TOKEN` | Needed by the backend to send the token creation notification |
| Mini app (Netlify) | `VITE_CSPRCLICK_APP_ID_TESTNET` | CSPR.click app id for Casper Test |
| Mini app (Netlify) | `VITE_CSPRCLICK_APP_ID_MAINNET` | CSPR.click app id for Casper mainnet |

A CSPR.click key is tied to one network, so create one key per network in the CSPR.click console and add the mini app domain to each. The app ids are public (embedded in the browser bundle): do not mark them as secret in Netlify.

### Agent API: create a token without Telegram

An AI agent (or any script) can create a token on Ghostminter through the API. **Your private key never leaves your machine**: TrappistAI only validates the request, uploads the logo and returns the **unsigned** transaction. You sign it locally and send it to a Casper node, and the wallet pays the mint fee (about 300 CSPR) and the initial buy on-chain. Ghostminter does not use x402, so this step is a normal node call. **On mainnet, the TrappistAI service itself is paid with x402** (a small fixed fee, `CREATE_TOKEN_FEE_USD`, $0.10 by default, set it to `0` to turn it off); the testnet is free. Both routes are also rate limited per IP (10 and 60 requests per minute).

1. **`POST /api/v1/agent/create-token`**

```json
{
  "network": "testnet",
  "sender": "<public key hex, 01... or 02...>",
  "name": "Football Coin",
  "symbol": "GOAL",
  "description": "The token of football fans",
  "projectUri": "https://example.com",
  "logoUrl": "https://example.com/logo.png",
  "initialBuy": "1000"
}
```

   - `network`: `testnet` (default) or `mainnet`, chosen per request.
   - `logoUrl` (public https image, uploaded to Ghostminter for you) **or** `iconUri` (already uploaded), exactly one. A logo generated with `POST /api/v1/agent/generate/image` can be passed here.
   - `initialBuy` in CSPR (minimum 1,000, default 1,000). `graduationThreshold` is optional (default 100,000 CSPR, minimum 5,000, and above `initialBuy`). `projectUri` defaults to `https://trappist.land`.
   - The request is refused with `400` if a field breaks Ghostminter's rules or if the wallet cannot cover `initialBuy` + the mint fee (checked on a Casper node, before any upload). A token that already exists with the same name or symbol only adds a warning: names are not unique.
   - The answer holds `transaction` (unsigned, `{"Version1": ...}`), `txHash`, `chainName`, `costCspr` (`initialBuy`, `mintFee`, `total`), `warnings` and `next` (the node URL and the status URL).

2. **Sign and submit** with a Casper SDK (for example `casper-js-sdk`): load the transaction, sign it with the private key of `sender`, and send it to a node of the same network. Do it within 30 minutes: Ghostminter only keeps the token metadata that long. A new `create-token` call produces a new transaction, so do not retry a creation that may already have been submitted without checking its status first.

3. **`GET /api/v1/agent/create-token/status/{txHash}?network=testnet&symbol=GOAL`**: poll every few seconds. `state` is `pending`, `failed` (with `error`) or `succeeded`; once Ghostminter indexes the token the answer also holds `tokenAddress`, `contractHash`, `ghostminterUrl` (the token page, `/tokens/{address}`) and `explorerUrl` (the transaction). Pass `symbol` to be sure to match the right token.

   **Optional callback**: add `callbackUrl` (an `https` URL on port 443, no credentials, public host) to the `create-token` request and TrappistAI will `POST` it the same JSON as the status answer once the token is created and indexed, or when the creation failed (up to 35 minutes after the call; after that, a `state: "expired"` notice). The delivery is retried 3 times and the connection is pinned to the address checked just before sending, redirects are not followed. It is **best effort**: the watch lives in the server memory, so a restart cancels it, and it is only a notification. Confirm with the status endpoint, which stays the source of truth. An invalid `callbackUrl` is refused before any payment.

Tests: `cd backend && python -m pytest tests`.

Complete example agent (Node, `npm install casper-js-sdk`): `CASPER_KEY_PEM=./secret_key.pem LOGO_PROMPT="a football club crest" NETWORK=testnet node scripts/agent_create_token.cjs`. It generates the logo with TrappistAI and pays for it with x402, calls `create-token` (paying the service fee with x402 on mainnet), checks and signs the transaction locally, sends it to the node and polls the status until the token is indexed (`DRY_RUN=1` stops before any payment or transaction; `LOGO_URL` uses an existing image instead; `MAX_X402_USD`, 1 by default, refuses any single x402 payment above that price). Validated end to end: logo paid with x402, token created on the Casper testnet and visible on Ghostminter.

**How the mainnet fee works**: the first `create-token` call is checked (rules, balance, name) and, if valid, answered with `HTTP 402` and a `PAYMENT-REQUIRED` challenge, so an invalid request is never charged. The agent sends a native CSPR transfer to the treasury and repeats **the same request** with `PAYMENT-SIGNATURE` (`{"deployJson": ..., "wallet": "<sender>"}` in base64). The payment must be made by the `sender` wallet itself and a payment can only be used once. If something fails after the payment, it is released: repeat the request with the same proof, nothing is charged twice.

**Which network pays what**

| What | Network | Paid to | Typical cost |
|---|---|---|---|
| Logo / any generation (x402) | **mainnet** (real CSPR) | TrappistAI | about 7 CSPR (about $0.01) |
| `create-token` service fee (x402) | **mainnet** only, free on testnet | TrappistAI | about 68 CSPR ($0.10) |
| Token creation (mint fee + initial buy) | the `network` you choose (`testnet` or `mainnet`) | Ghostminter, on-chain | about 1,266 CSPR with a 1,000 CSPR initial buy |

The x402 payment is **always settled on mainnet**, even when the token is created on the testnet, so a wallet testing on the testnet still needs a few real CSPR (or a `LOGO_URL`) for the logo. The `PAYMENT-REQUIRED` challenge states the network (`casper:casper`). The mint fee is a budget: the real cost of a creation with a 1,000 CSPR initial buy was about 1,266 CSPR. Keep the PEM file out of git (`*.pem` is ignored).

---

## 🔍 SEO & Blog

The frontend includes prerendered SEO pages and a blog to improve discoverability for keywords like `x402 AI generator`, `AI image generator crypto` and `Casper blockchain AI`.

- `/x402` — landing page explaining the x402 payment flow
- `/blog` — list of guides and tutorials
- `/blog/what-is-x402-ai-payments`
- `/blog/build-ai-agent-x402`
- `/blog/ai-generation-casper-blockchain`

---

## 🔧 Configuration

### Required Environment Variables

**Backend** (`.env`):
```bash
DATABASE_URL=postgresql://user:pass@localhost:5432/trappistai
RECEIVER_WALLET=your-public-key
RECEIVER_ACCOUNT_HASH=your-account-hash-without-prefix
CSPR_CLOUD_KEY=your-cspr-cloud-api-key
WAVESPEED_API_KEY=your-wavespeed-api-key
GROQ_API_KEY=your-groq-api-key
ALLOWED_ORIGINS=http://localhost:5173
```

**Frontend** (`.env`):
```bash
VITE_API_URL=http://localhost:8000
VITE_RECEIVER_WALLET=your-public-key
```

---

## 📡 API Endpoints

### User
- `GET /api/user/{wallet}/balance` — Get token balance
- `GET /api/user/{wallet}/payments` — Get payment history

### Payments
- `POST /api/payments/verify` — Manual payment verification

### Generation
- `POST /api/generate/image` — Generate image ($0.01, USD credits)
- `POST /api/generate/music` — Generate music ($0.35)
- `POST /api/generate/3d` — Generate 3D model ($0.50-$0.75)
- `POST /api/chat` — AI chat (free)

### Casper token launcher
- `POST /api/webhook/token-created` — Called by the mini app after signing a token creation; sends the result to the user in Telegram (requires a valid Telegram `initData`)
- `POST /api/v1/agent/create-token` — Agent API: returns the unsigned token creation transaction (see [Agent API](#agent-api-create-a-token-without-telegram))
- `GET /api/v1/agent/create-token/status/{txHash}` — Agent API: state of a creation and the token links

### x402 Agent (example)
- `POST /api/v1/agent/generate/image` — Example resource protected by the x402 payment protocol (`PAYMENT-SIGNATURE` header required after the 402 challenge). The same pattern can be applied to music, 3D, or other agent resources.

---

## 🧪 Testing

### Test Database Connection
```bash
cd backend
python db.py
```

### Test WaveSpeed API
```bash
cd backend
python wavespeed.py
```

### Test CSPR Listener (standalone)
```bash
cd backend
python cspr_listener.py
```

---

## 🔐 Security

- ✅ All secrets in `.env` (excluded from git)
- ✅ PostgreSQL with prepared statements (SQL injection protection)
- ✅ Rate limiting on all endpoints
- ✅ CORS restricted to allowed origins
- ✅ Transaction hash uniqueness enforced
- ✅ Mainnet-only payment validation

**DO NOT**:
- Hardcode API keys
- Commit `.env` files
- Expose private keys
- Run testnet in production

---

## 📈 Pricing Model

### Generation prices (USD credits)
- Image (FLUX): $0.01
- Music (HeartMuLa / MiniMax HD): $0.35
- 3D (no texture): $0.50
- 3D (with texture): $0.75
- Video 5s / 10s (Seedance 1.5): $0.50 / $1.00
- Text-to-Speech: $0.005
- Chat: Free

### Credit packs
- Starter $2.20 • Small $5 • Medium $10 (credits are cumulative, a custom amount will come later)

### WaveSpeed.ai API Costs
- FLUX.1-schnell: $0.003
- HeartMuLa: $0.10
- MiniMax Music 2.5 HD: $0.15
- Hunyuan-3D V3.1: $0.0225
- Tripo3D v2.5: $0.30

**Margins**: 200% - 900% depending on service

---

## 🛠️ Tech Stack

### Backend
- **FastAPI**: Web framework
- **SQLAlchemy**: ORM
- **websockets**: CSPR.cloud streaming
- **httpx**: Async HTTP client
- **SlowAPI**: Rate limiting
- **python-telegram-bot**: Telegram bot (@TrappistAI_bot)

### Frontend
- **React 18**: UI library
- **Vite**: Build tool
- **TailwindCSS**: Styling
- **Axios**: HTTP client
- **Lucide React**: Icons
- **Casper JS SDK**: Wallet integration

### Infrastructure
- **PostgreSQL**: Database
- **Docker**: Containerization
- **CSPR.cloud**: Payment streaming
- **Ghostminter**: Casper token launchpad (bonding curve)
- **WaveSpeed.ai**: AI generation

---

## 📝 TODO

- [ ] Add 3D generation (Hunyuan/Tripo integration)
- [ ] Implement Groq chat streaming
- [ ] Add generation history page
- [ ] Add admin dashboard
- [ ] Deploy to production (VPS/Cloud)
- [ ] Add analytics (user activity, revenue tracking)
- [ ] Implement referral system
- [ ] Add social sharing (Twitter, Discord)

---

## 🤝 Contributing

1. Fork the repository
2. Create feature branch (`git checkout -b feature/AmazingFeature`)
3. Commit changes (`git commit -m 'Add AmazingFeature'`)
4. Push to branch (`git push origin feature/AmazingFeature`)
5. Open Pull Request

---

## 📄 License

MIT License - see [LICENSE](LICENSE) for details

---

## 🙏 Credits

- **WaveSpeed.ai**: AI generation APIs
- **CSPR.cloud**: Casper blockchain streaming
- **Groq**: LLM inference
- **Casper Labs**: Blockchain infrastructure

---

## 📧 Support

- **Email**: support@trappistai.com
- **Discord**: [Join our server](https://discord.gg/trappistai)
- **Twitter**: [@TrappistAI](https://twitter.com/TrappistAI)

---

**Built with 💜 by the TrappistAI Team**
