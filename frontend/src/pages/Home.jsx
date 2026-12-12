import { Link } from 'react-router-dom'
import { Image, Music, Box, MessageSquare, Sparkles, Video, Mic, Rocket } from 'lucide-react'
import SEO from '../components/SEO'

const BOT_URL = 'https://t.me/TrappistAI_bot'

// Same values as the USD credit packs sold on /buy-credits
const CREDIT_PACKS = [
  { name: 'Starter', usd: 2.2 },
  { name: 'Small', usd: 5 },
  { name: 'Medium', usd: 10, popular: true },
]

const FEATURES = [
  { icon: <Image className="w-10 h-10" />, title: 'Image Generation', description: 'FLUX.1-schnell • 1024x1024', cost: '$0.01' },
  { icon: <Music className="w-10 h-10" />, title: 'Music Creation', description: 'HeartMuLa & MiniMax 2.5 HD', cost: '$0.35' },
  { icon: <Video className="w-10 h-10" />, title: 'Video Generation', description: 'Seedance 1.5 • text or image to video', cost: '$0.50 - $1.00' },
  { icon: <Box className="w-10 h-10" />, title: '3D Models', description: 'Hunyuan & Tripo3D', cost: '$0.50 - $0.75' },
  { icon: <Mic className="w-10 h-10" />, title: 'Text-to-Speech', description: 'FR / EN voices', cost: '$0.005' },
  { icon: <MessageSquare className="w-10 h-10" />, title: 'AI Chat', description: 'Groq LLM', cost: 'Free' },
]

const TOKEN_STEPS = [
  { title: 'Open the bot', text: 'Send /createtoken to @TrappistAI_bot on Telegram. Use /network to pick Casper testnet or mainnet.' },
  { title: 'Answer 6 questions', text: 'Name, symbol, description, project link, logo picture and your initial buy.' },
  { title: 'Sign in the mini app', text: 'Review the summary, then tap "Sign & Create" and sign with your Casper wallet.' },
  { title: 'Get notified', text: 'The bot confirms your token and sends you its Ghostminter and CSPR.live links.' },
]

export default function Home() {
  return (
    <div className="container mx-auto px-4 py-16">
      <SEO
        title="TrappistAI - AI Generator & Casper Token Launcher on Casper Blockchain"
        description="Generate images, music, videos, 3D models and voice with AI, and launch your own token on Casper from Telegram. Pay with CSPR or via the x402 payment protocol."
        keywords="AI generator, image generator, music generator, video generator, 3D model generator, Casper token launcher, Ghostminter, Casper blockchain, CSPR, crypto AI, x402, TrappistAI"
      />

      {/* Hero */}
      <div className="text-center mb-16">
        <h1 className="text-6xl font-bold text-green-400 mb-4">
          Create with <span className="gradient-text">AI</span>
        </h1>
        <p className="text-green-300/80 text-xl mb-8">
          Generate images, music, videos, 3D models and voice, and launch your own token on Casper
        </p>
        <p className="text-green-300/60 mb-8">
          Powered by Casper blockchain • Pay with CSPR
        </p>
        
        <div className="flex justify-center flex-wrap gap-4">
          <Link
            to="/generate"
            className="bg-green-500 text-black px-8 py-3 rounded-lg font-semibold hover:scale-105 transition hover:bg-green-400 hover:shadow-lg hover:shadow-green-500/50"
          >
            Start Creating
          </Link>
          <a
            href={BOT_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="glass border border-green-500/30 px-8 py-3 rounded-lg text-green-300 font-semibold hover:border-green-400/50 transition"
          >
            Open the Telegram bot
          </a>
          <Link
            to="/buy-credits"
            className="glass border border-green-500/30 px-8 py-3 rounded-lg text-green-300 font-semibold hover:border-green-400/50 transition"
          >
            Buy Credits
          </Link>
        </div>
      </div>

      {/* Features */}
      <div className="grid md:grid-cols-2 lg:grid-cols-3 gap-6">
        {FEATURES.map((feature, i) => (
          <div
            key={i}
            className="glass p-6 rounded-xl border border-green-500/30 hover:border-green-400/50 transition"
          >
            <div className="text-green-400 mb-4">{feature.icon}</div>
            <h3 className="text-green-300 font-semibold text-lg mb-2">{feature.title}</h3>
            <p className="text-green-300/70 text-sm mb-3">{feature.description}</p>
            <div className="flex items-center space-x-1 text-yellow-300 text-sm">
              <Sparkles className="w-4 h-4" />
              <span>{feature.cost}</span>
            </div>
          </div>
        ))}
      </div>

      {/* Casper token launcher */}
      <section className="mt-20 max-w-5xl mx-auto text-center">
        <div className="text-green-400 flex justify-center mb-4">
          <Rocket className="w-12 h-12" />
        </div>
        <h2 className="text-3xl font-bold text-green-400 mb-4">Launch your token on Casper</h2>
        <p className="text-green-200/70 mb-10 max-w-3xl mx-auto">
          Create a memecoin in minutes from Telegram, powered by Ghostminter. Your token trades on a bonding
          curve, then graduates to CSPR.trade automatically. Then use the bot's tools (images, memes, music,
          videos) to promote it.
        </p>
        <div className="grid md:grid-cols-2 lg:grid-cols-4 gap-6 text-left">
          {TOKEN_STEPS.map((step, i) => (
            <div key={i} className="glass p-6 rounded-xl border border-green-500/30">
              <div className="text-yellow-300 font-bold mb-2">Step {i + 1}</div>
              <h3 className="text-green-300 font-semibold mb-2">{step.title}</h3>
              <p className="text-green-300/70 text-sm">{step.text}</p>
            </div>
          ))}
        </div>
        <a
          href={BOT_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-block mt-10 bg-green-500 text-black px-8 py-3 rounded-lg font-semibold hover:scale-105 transition hover:bg-green-400 hover:shadow-lg hover:shadow-green-500/50"
        >
          Create my token on Telegram
        </a>
        <p className="text-green-300/50 text-sm mt-3">Supply 1 billion, 9 decimals. Casper network fee applies (about 300 CSPR).</p>
      </section>

      {/* SEO / x402 section */}
      <section className="mt-20 max-w-3xl mx-auto text-center">
        <h2 className="text-3xl font-bold text-green-400 mb-6">
          Programmable AI Payments with x402
        </h2>
        <p className="text-green-200/70 mb-6">
          TrappistAI integrates the x402 protocol so developers can pay for AI image, music and 3D
          generation programmatically with native CSPR. No subscription, no custody — just standard
          HTTP 402 payments settled on the Casper blockchain.
        </p>
        <Link
          to="/x402"
          className="inline-block glass border border-green-500/30 px-8 py-3 rounded-lg text-green-300 font-semibold hover:border-green-400/50 transition"
        >
          Learn about x402 AI generation
        </Link>
      </section>

      {/* Credit packs (USD) */}
      <div className="mt-16 text-center">
        <h2 className="text-3xl font-bold text-green-400 mb-3">Simple Pricing</h2>
        <p className="text-green-300/60 mb-8">
          Pay as you go in USD credits, paid in CSPR at the live rate. No subscription, credits never expire.
        </p>
        <div className="flex justify-center flex-wrap gap-4">
          {CREDIT_PACKS.map((pack) => (
            <Link
              key={pack.name}
              to="/buy-credits"
              className={`glass p-6 rounded-xl w-40 transition hover:scale-105 ${
                pack.popular
                  ? 'border border-green-400 shadow-lg shadow-green-500/50'
                  : 'border border-green-500/30 hover:border-green-400/50'
              }`}
            >
              {pack.popular && <div className="text-green-400 text-xs font-semibold mb-1">POPULAR</div>}
              <h3 className="text-green-300 font-bold text-lg mb-2">{pack.name}</h3>
              <p className="text-green-400 text-3xl font-bold">${pack.usd.toFixed(2)}</p>
              <p className="text-green-300/60 text-sm">USD credits</p>
            </Link>
          ))}
        </div>
      </div>
    </div>
  )
}
