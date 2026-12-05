# TrappistAI

**Multi-modal AI Generation Platform** powered by **Casper Blockchain**

Generate images, music, 3D models, and chat with AI. Pay with CSPR (Casper Network native token).

---

## 🚀 Features

- **🎨 Image Generation**: FLUX.1-schnell (1024x1024) — **$0.01 USD**
- **🎵 Music Creation**: HeartMuLa & MiniMax 2.5 HD — **$0.35 USD**
- **🎬 Video Generation**: ByteDance Seedance 1.5 Pro (text→video & image→video) — **$0.50-$1.00 USD**
- **📦 3D Models**: Hunyuan 3D & Tripo3D — **$0.50-$0.75 USD**
- **🎙 Text-to-Speech**: Edge TTS, FR/EN voices — **$0.005 USD**
- **🤖 Telegram Bot**: all generation features + voice notes (/tts)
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
| **Text-to-Speech** (FR/EN voices) | $0.005 | $0.005 | $0.005 |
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
│   ├── db.py         # PostgreSQL operations
│   ├── wavespeed.py  # WaveSpeed.ai client
│   └── schema.sql    # Database schema
├── frontend/         # React + Vite
│   └── src/
│       ├── App.jsx
│       ├── pages/    # Home, Generate, BuyCredits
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
git clone https://github.com/yourusername/trappistai.git
cd trappistai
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
createdb piranai

# Apply schema
psql -U piranai -d piranai -f schema.sql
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

See [docs/API_AGENT_X402.md](docs/API_AGENT_X402.md) for the full agent x402 reference.

---

## � SEO & Blog

The frontend includes prerendered SEO pages and a blog to improve discoverability for keywords like `x402 AI generator`, `AI image generator crypto` and `Casper blockchain AI`.

- `/x402` — landing page explaining the x402 payment flow
- `/blog` — list of guides and tutorials
- `/blog/what-is-x402-ai-payments`
- `/blog/build-ai-agent-x402`
- `/blog/ai-generation-casper-blockchain`

---

## �🔧 Configuration

### Required Environment Variables

**Backend** (`.env`):
```bash
DATABASE_URL=postgresql://user:pass@localhost:5432/piranai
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
- `POST /api/generate/image` — Generate image (1 token, balance-based)
- `POST /api/generate/music` — Generate music (10-15 tokens)
- `POST /api/generate/3d` — Generate 3D model (20-30 tokens)
- `POST /api/chat` — AI chat (free)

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

### Token Costs
- Image (FLUX): 1 token ($0.03)
- Music (HeartMuLa): 10 tokens ($0.30)
- Music (MiniMax HD): 15 tokens ($0.45)
- 3D (no texture): 5 tokens ($0.15)
- 3D (with texture): 20 tokens ($0.60)
- Chat: Free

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
