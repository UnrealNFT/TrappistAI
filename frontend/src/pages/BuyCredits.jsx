import { useState } from 'react'
import { Wallet, Loader2, CheckCircle, XCircle, AlertCircle, ChevronDown } from 'lucide-react'
import { CLPublicKey, DeployUtil } from 'casper-js-sdk'
import SEO from '../components/SEO'

// USD Credit Packs (mainnet x402 pricing)
const PACKAGES = [
  { name: 'Starter', pack: 'starter', usd: 2.20, popular: false },
  { name: 'Small', pack: 'small', usd: 5.00, popular: false },
  { name: 'Medium', pack: 'medium', usd: 10.00, popular: true },
  { name: 'Large', pack: 'large', usd: 20.00, popular: false },
  { name: 'XL', pack: 'xl', usd: 50.00, popular: false },
]

const PRICING = [
  { emoji: '🎨', name: 'Image (FLUX)', usd: '$0.01' },
  { emoji: '🎙️', name: 'Text-to-Speech (FR/EN)', usd: '$0.005' },
  { emoji: '🎵', name: 'Music (HeartMuLa / MiniMax 2.5)', usd: '$0.35' },
  { emoji: '🧊', name: '3D Model (no texture)', usd: '$0.50' },
  { emoji: '🎨', name: '3D Model (with texture)', usd: '$0.75' },
  { emoji: '🎬', name: 'Video 5s (Seedance 1.5)', usd: '$0.50' },
  { emoji: '🎬', name: 'Video 10s (Seedance 1.5)', usd: '$1.00' },
]

const CASPER_CONFIG = {
  receiverWallet: '0202e5a88e2baf0306484eced583f8642902752668b4b91070dc2abd01d6304d2cd8',
  chainName: 'casper', // 'casper' mainnet, 'casper-test' testnet
  paymentAmount: '100000000' // 0.1 CSPR gas
}

export default function BuyCredits({ wallet, balance, provider, onPurchaseComplete }) {
  const [selected, setSelected] = useState(null)
  const [paying, setPaying] = useState(false)
  const [verifying, setVerifying] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState(false)
  const [txHash, setTxHash] = useState('')
  const [showPricing, setShowPricing] = useState(false)
  const [amountCspr, setAmountCspr] = useState(null)

  const handlePayWithWallet = async () => {
    if (!wallet) {
      setError('Please connect your wallet first')
      return
    }

    if (!provider) {
      setError('Wallet provider not available. Please reconnect your wallet.')
      return
    }

    if (!selected) {
      setError('Please select a package')
      return
    }

    setPaying(true)
    setError('')
    setSuccess(false)

    try {
      console.log('🚀 Step 1: Fetching payment requirements for', selected.pack, 'pack...')

      // Step 1: Get payment requirements from backend (HTTP 402)
      const requirementsResponse = await fetch(
        `${import.meta.env.VITE_API_URL}/api/v1/agent/buy-credits?pack=${selected.pack}`,
        { method: 'GET' }
      )

      if (requirementsResponse.status !== 402) {
        throw new Error(`Expected HTTP 402, got ${requirementsResponse.status}`)
      }

      // Extract PAYMENT-REQUIRED header (base64 encoded JSON)
      const paymentRequiredHeader = requirementsResponse.headers.get('PAYMENT-REQUIRED')
      if (!paymentRequiredHeader) {
        throw new Error('Missing PAYMENT-REQUIRED header')
      }

      let requirements
      try {
        const decoded = atob(paymentRequiredHeader)
        requirements = JSON.parse(decoded)
      } catch (e) {
        throw new Error('Failed to decode PAYMENT-REQUIRED header: ' + e.message)
      }

      console.log('✅ Payment requirements received:', requirements)

      // Extract amount in motes from x402 requirements
      const amountMotes = requirements.accepts[0].amount
      const amountCsprValue = parseInt(amountMotes) / 1_000_000_000
      setAmountCspr(amountCsprValue)

      console.log('✅ Wallet provider OK')

      const isConnected = await provider.isConnected()
      if (!isConnected) {
        throw new Error('Wallet not connected. Please reconnect.')
      }

      console.log('✅ Creating Casper deploy...')
      console.log('   Amount:', amountMotes, 'motes (', amountCsprValue.toFixed(2), 'CSPR)')

      const senderPublicKey = CLPublicKey.fromHex(wallet)
      const receiverPublicKey = CLPublicKey.fromHex(CASPER_CONFIG.receiverWallet)

      const deployParams = new DeployUtil.DeployParams(
        senderPublicKey,
        CASPER_CONFIG.chainName,
        1,
        1800000
      )

      // Use x402 transfer ID prefix if available
      const transferId = Date.now()
      const transferArgs = DeployUtil.ExecutableDeployItem.newTransfer(
        amountMotes,
        receiverPublicKey,
        null,
        transferId
      )

      const payment = DeployUtil.standardPayment(CASPER_CONFIG.paymentAmount)
      const deploy = DeployUtil.makeDeploy(deployParams, transferArgs, payment)
      const deployJSON = DeployUtil.deployToJson(deploy)

      console.log('📝 Deploy created, requesting signature...')

      const signedResult = await provider.sign(JSON.stringify(deployJSON), wallet)
      if (!signedResult || signedResult.cancelled) {
        throw new Error('Payment cancelled')
      }

      console.log('✅ Deploy signed!')

      const deployHash = Array.from(deploy.hash)
        .map((b) => b.toString(16).padStart(2, '0'))
        .join('')

      setTxHash(deployHash)

      const signatureHex = Array.from(signedResult.signature)
        .map((b) => b.toString(16).padStart(2, '0'))
        .join('')

      const deployJson = DeployUtil.deployToJson(deploy)
      deployJson.deploy.header.account = deployJson.deploy.header.account.toLowerCase()

      const keyPrefix = wallet.substring(0, 2)
      deployJson.deploy.approvals = [
        {
          signer: senderPublicKey.toHex().toLowerCase(),
          signature: keyPrefix + signatureHex
        }
      ]

      console.log('📡 Step 2: Submitting signed deploy to x402 endpoint...')
      setPaying(false)
      setVerifying(true)

      // Create x402 PAYMENT-SIGNATURE (base64 encoded JSON)
      const paymentSignature = {
        deployJson: deployJson.deploy,
        wallet: wallet.toLowerCase()
      }
      const signatureB64 = btoa(JSON.stringify(paymentSignature))

      // Step 2: POST to x402 endpoint with PAYMENT-SIGNATURE header
      const submitResponse = await fetch(`${import.meta.env.VITE_API_URL}/api/v1/agent/buy-credits`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'PAYMENT-SIGNATURE': signatureB64
        }
      })

      const submitData = await submitResponse.json()
      const confirmedHash = submitData.deployHash

      console.log('✅ Deploy sent to mainnet:', confirmedHash)

      if (submitResponse.ok && submitData.success) {
        console.log('✅ Payment settled! Credits added.')
        setSuccess(true)
        setVerifying(false)

        setTimeout(() => {
          onPurchaseComplete()
          setSelected(null)
          setTxHash('')
          setSuccess(false)
        }, 3000)
      } else if (submitResponse.status === 202 || submitData.pending) {
        console.warn('⏳ Mainnet confirmation pending - waiting for settlement...')

        let attempts = 0
        const maxAttempts = 60  // 10 minutes with 10s polls

        const pollInterval = setInterval(async () => {
          attempts++
          console.log(`🔄 Checking mainnet settlement (attempt ${attempts}/${maxAttempts})...`)

          try {
            // Poll the same endpoint - it will return 202 until settled
            const retryResponse = await fetch(`${import.meta.env.VITE_API_URL}/api/v1/agent/buy-credits`, {
              method: 'POST',
              headers: {
                'Content-Type': 'application/json',
                'PAYMENT-SIGNATURE': signatureB64
              }
            })

            const retryData = await retryResponse.json()

            if (retryResponse.ok && retryData.success) {
              console.log('✅ Mainnet settlement confirmed! Credits added.')
              clearInterval(pollInterval)
              setSuccess(true)
              setVerifying(false)
              setError('')

              setTimeout(() => {
                onPurchaseComplete()
                setSelected(null)
                setTxHash('')
                setSuccess(false)
              }, 3000)
            } else if (attempts >= maxAttempts) {
              console.warn('❌ Mainnet confirmation timeout after 10 minutes')
              clearInterval(pollInterval)
              setVerifying(false)
              setError(
                '⏳ Blockchain confirmation is taking longer than expected. Your payment has been submitted on mainnet. Please check your balance in a few minutes. If not credited, contact support with your transaction hash.'
              )
            }
          } catch (pollError) {
            console.error('Poll error:', pollError)
            if (attempts >= maxAttempts) {
              clearInterval(pollInterval)
              setVerifying(false)
              setError('Unable to verify mainnet settlement. Please check the transaction on CSPR.live.')
            }
          }
        }, 10000)

        setError(
          '⏳ Waiting for mainnet settlement... Checking automatically every 10 seconds. Please wait, do not close this page.'
        )
      } else {
        throw new Error(submitData.detail || submitData.error || 'Payment submission failed')
      }
    } catch (err) {
      console.error('❌ Payment error:', err)
      setError(err.message || 'Payment failed. Please try again.')
      setPaying(false)
      setVerifying(false)
    }
  }

  return (
    <div className="min-h-screen bg-black p-6">
      <SEO
        title="Buy AI Generation Credits with CSPR | TrappistAI"
        description="Buy credits to generate images, music, 3D models and chat with AI on TrappistAI. Pay with CSPR tokens on Casper blockchain."
        keywords="buy AI credits, CSPR credits, AI generation credits, Casper blockchain payment"
      />

      <div className="container mx-auto max-w-4xl">
        <h1 className="text-5xl font-bold text-green-400 mb-4 text-center">Buy Credits</h1>
        <p className="text-green-300/70 text-center text-lg mb-12">
          Pay with Casper Wallet - Instant & Secure
        </p>

        <div className="grid grid-cols-1 md:grid-cols-5 gap-4 mb-12">
          {PACKAGES.map((pkg, i) => (
            <div
              key={i}
              onClick={() => setSelected(pkg)}
              className={`cursor-pointer p-6 rounded-2xl border-2 transition-all transform hover:scale-105 ${
                selected?.pack === pkg.pack
                  ? 'glass border-green-400 shadow-2xl shadow-green-500/50 scale-105'
                  : 'glass border-green-500/30 hover:border-green-400/50'
              }`}
            >
              {pkg.popular && (
                <div className="text-green-400 text-xs font-bold mb-3 flex items-center gap-1 animate-pulse">
                  ✨ POPULAR
                </div>
              )}
              <h3 className="text-green-300 font-bold text-xl mb-3">{pkg.name}</h3>
              <p className="text-green-400 text-4xl font-bold mb-1">${pkg.usd.toFixed(2)}</p>
              <p className="text-green-300/60 text-sm mb-4">USD credits</p>
              <div className="border-t border-green-500/30 pt-3">
                <p className="text-green-400 font-semibold text-sm">{pkg.pack}</p>
              </div>
            </div>
          ))}
        </div>

        {/* Pricing table - collapsible */}
        <div className="glass rounded-2xl border border-green-500/30 mb-12 overflow-hidden">
          <button
            onClick={() => setShowPricing(!showPricing)}
            className="w-full flex items-center justify-between p-6 hover:bg-green-500/10 transition"
          >
            <span className="text-green-400 font-bold text-lg md:text-xl">
              💎 Pricing by Feature (USD Credits)
            </span>
            <ChevronDown
              className={`w-6 h-6 text-green-400 transition-transform duration-300 ${
                showPricing ? 'rotate-180' : ''
              }`}
            />
          </button>

          {showPricing && (
            <div className="px-4 md:px-6 pb-6">
              <table className="w-full text-left">
                <thead>
                  <tr className="border-b border-green-500/30">
                    <th className="py-3 text-green-300/70 font-semibold text-sm">Feature</th>
                    <th className="py-3 text-green-300/70 font-semibold text-sm text-right">Cost (USD)</th>
                  </tr>
                </thead>
                <tbody>
                  {PRICING.map((item) => (
                    <tr
                      key={item.name}
                      className="border-b border-green-500/10 hover:bg-green-500/5 transition"
                    >
                      <td className="py-3 text-green-300 text-sm md:text-base">
                        {item.emoji} {item.name}
                      </td>
                      <td className="py-3 text-green-400 font-bold text-right text-sm md:text-base">
                        {item.usd}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>

              <div className="mt-4 space-y-1 text-xs md:text-sm text-green-300/60">
                <p>🔊 Soundtrack always included on videos — no extra charge</p>
                <p>🖼️→🎬 Image-to-video available at the same price</p>
                <p>🎁 Failed generations are automatically refunded</p>
                <p>💬 AI Chat is free — 0 tokens</p>
              </div>
            </div>
          )}
        </div>

        {selected && (
          <div className="glass p-8 rounded-2xl border border-green-500/30 shadow-2xl shadow-green-500/20">
            <h2 className="text-3xl font-bold text-green-400 mb-6">
              Buy {selected.name} Credits — ${selected.usd.toFixed(2)} USD
            </h2>

            {!wallet ? (
              <div className="text-center py-12 glass rounded-xl border border-green-500/30">
                <AlertCircle className="w-16 h-16 text-green-400 mx-auto mb-4" />
                <p className="text-green-300 text-lg mb-6">
                  Please connect your Casper Wallet to continue
                </p>
                <button
                  onClick={() => (window.location.href = '/')}
                  className="bg-green-500 text-black font-bold px-8 py-4 rounded-lg hover:shadow-lg hover:shadow-green-500/50 transition-all hover:bg-green-400"
                >
                  Connect Wallet
                </button>
              </div>
            ) : (
              <>
                <div className="mb-8 glass p-6 rounded-xl border border-green-500/30">
                  <div className="flex justify-between items-center mb-4">
                    <span className="text-green-300/80 text-lg">Package:</span>
                    <span className="text-2xl font-bold text-green-400">{selected.name}</span>
                  </div>
                  <div className="flex justify-between items-center mb-4">
                    <span className="text-green-300/80 text-lg">Amount in USD:</span>
                    <span className="text-3xl font-bold text-green-400">${selected.usd.toFixed(2)}</span>
                  </div>
                  <div className="flex justify-between items-center mb-4">
                    <span className="text-green-300/80 text-lg">Amount in CSPR:</span>
                    <span className="text-2xl font-bold text-green-300">{amountCspr ? (amountCspr / 1_000_000_000).toFixed(2) : '—'} CSPR</span>
                  </div>
                  <div className="flex justify-between items-center">
                    <span className="text-green-300/80">Your wallet:</span>
                    <span className="text-sm text-green-300 font-mono bg-black/30 px-3 py-1 rounded">
                      {wallet.slice(0, 12)}...{wallet.slice(-8)}
                    </span>
                  </div>
                  <p className="text-green-300/50 text-xs mt-4">💡 CSPR amount is calculated dynamically based on current market rate</p>
                </div>

                {error && (
                  <div className="mb-6 p-4 bg-red-500/20 border-2 border-red-500/50 rounded-xl flex items-start gap-3">
                    <XCircle className="w-6 h-6 text-red-300 flex-shrink-0 mt-0.5" />
                    <div>
                      <p className="text-red-300 font-semibold mb-1">Status</p>
                      <p className="text-red-200 text-sm">{error}</p>
                    </div>
                  </div>
                )}

                {success && (
                  <div className="mb-6 p-4 bg-green-500/20 border-2 border-green-500/50 rounded-xl flex items-start gap-3">
                    <CheckCircle className="w-6 h-6 text-green-300 flex-shrink-0 mt-0.5" />
                    <div>
                      <p className="text-green-300 font-bold text-lg">Payment Successful! 🎉</p>
                      <p className="text-green-200 text-sm mt-1">
                        ✅ ${selected.usd.toFixed(2)} USD credits have been added to your account
                      </p>
                    </div>
                  </div>
                )}

                {txHash && !success && (
                  <div className="mb-6 p-4 glass border-2 border-green-500/50 rounded-xl">
                    <p className="text-green-400 font-semibold mb-2">Transaction Submitted</p>
                    <p className="text-green-300 text-xs mb-2">Deploy Hash:</p>
                    <code className="text-green-400 text-xs break-all block bg-black/30 p-2 rounded">
                      {txHash}
                    </code>
                    <a
                      href={`https://cspr.live/deploy/${txHash}`}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-green-400 hover:text-green-300 underline text-sm mt-2 inline-block"
                    >
                      View on CSPR.live →
                    </a>
                  </div>
                )}

                <button
                  onClick={handlePayWithWallet}
                  disabled={paying || verifying || success}
                  className="w-full bg-green-500 text-black font-bold py-5 rounded-xl text-lg hover:shadow-2xl hover:shadow-green-500/50 transition-all disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-3 mb-6 hover:bg-green-400"
                >
                  {paying ? (
                    <>
                      <Loader2 className="w-6 h-6 animate-spin" />
                      <span>Preparing x402 payment...</span>
                    </>
                  ) : verifying ? (
                    <>
                      <Loader2 className="w-6 h-6 animate-spin" />
                      <span>Waiting for mainnet settlement...</span>
                    </>
                  ) : success ? (
                    <>
                      <CheckCircle className="w-6 h-6" />
                      <span>Payment Complete!</span>
                    </>
                  ) : (
                    <>
                      <Wallet className="w-6 h-6" />
                      <span>Pay with Casper Wallet (mainnet)</span>
                    </>
                  )}
                </button>

                <div className="p-4 glass border border-green-500/30 rounded-xl">
                  <p className="text-green-300 text-sm leading-relaxed">
                    💡 <strong>How it works (x402):</strong> Click the button to sign with Casper Wallet.
                    Your payment will be submitted to Casper mainnet. Credits are added automatically
                    after mainnet settlement (usually 30 seconds - 2 minutes).
                  </p>
                </div>

                <div className="mt-6 text-center">
                  <p className="text-green-300/60 text-sm">
                    Need help?{' '}
                    <aa
                      href="https://cspr.live/"
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-green-400 hover:text-green-300 underline font-semibold"
                    >
                      View on CSPR.live →
                    </a>
                  </p>
                </div>
              </>
            )}
          </div>
        )}

        <div className="mt-8 text-center">
          <p className="text-green-300/50 text-sm">
            � All transactions are on <strong>Casper Mainnet</strong> via x402 protocol.
            Credits appear after mainnet settlement confirmation.
          </p>
        </div>
      </div>
    </div>
  )
}