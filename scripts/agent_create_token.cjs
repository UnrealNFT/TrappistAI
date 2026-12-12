#!/usr/bin/env node
/**
 * Example agent: create a token on Ghostminter (Casper) through the TrappistAI API.
 *
 * The private key stays on this machine. The API only returns an UNSIGNED transaction; this script signs it
 * locally, sends it to a Casper node (that is where the mint fee and the initial buy are paid) and then polls
 * the status endpoint.
 *
 * Setup:   npm install casper-js-sdk
 * Usage:   CASPER_KEY_PEM=./secret_key.pem node scripts/agent_create_token.cjs
 *
 * Environment variables
 *   CASPER_KEY_PEM   path to the PEM private key of the paying wallet (required, never commit it)
 *   TRAPPIST_API     API base URL           (default https://trappistai-backend.onrender.com)
 *   NETWORK          testnet | mainnet      (default testnet)
 *   TOKEN_NAME, TOKEN_SYMBOL, TOKEN_DESCRIPTION, PROJECT_URI
 *   LOGO_PROMPT      generate the logo with TrappistAI and pay for it with x402 (real CSPR on the network of the
 *                    challenge, mainnet in production, about 5 CSPR). Wins over LOGO_URL.
 *   LOGO_URL         public https image to use instead
 *   MAX_X402_USD     refuse any single x402 payment above this many USD (default 1)
 *   CALLBACK_URL     optional https URL that TrappistAI calls once the token is created or has failed
 *   INITIAL_BUY      CSPR, minimum 1000     (default 1000)
 *   DRY_RUN=1        build and sign but do not send the transaction
 */
const fs = require('fs')
const sdk = require('casper-js-sdk')

const NODES = {
  testnet: 'https://node.testnet.casper.network/rpc',
  mainnet: 'https://node.mainnet.casper.network/rpc',
}
const env = process.env
const API = (env.TRAPPIST_API || 'https://trappistai-backend.onrender.com').replace(/\/$/, '')
// Where the paid image generation lives (same server by default)
const X402_API = (env.X402_API || API).replace(/\/$/, '')
const NETWORK = env.NETWORK || 'testnet'
// Never pay more than this (USD) for a single x402 request, whatever the server asks
const MAX_X402_USD = Number(env.MAX_X402_USD || 1)

function loadKey(path) {
  const pem = fs.readFileSync(path, 'utf8')
  // "EC PRIVATE KEY" is secp256k1, a plain "PRIVATE KEY" is ed25519
  const algorithm = pem.includes('EC PRIVATE KEY') ? sdk.KeyAlgorithm.SECP256K1 : sdk.KeyAlgorithm.ED25519
  return sdk.PrivateKey.fromPem(pem, algorithm)
}

async function api(path, options) {
  const res = await fetch(`${API}${path}`, options)
  const body = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(`${res.status} ${JSON.stringify(body.detail || body)}`)
  return body
}

async function balanceCspr(nodeUrl, publicKeyHex) {
  const res = await fetch(nodeUrl, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      jsonrpc: '2.0',
      id: 1,
      method: 'query_balance',
      params: { purse_identifier: { main_purse_under_public_key: publicKeyHex } },
    }),
  })
  const body = await res.json()
  return body.result ? Number(BigInt(body.result.balance)) / 1e9 : 0
}

/**
 * POST to a paid endpoint with x402: 402 challenge -> native CSPR transfer to the treasury (signed here and
 * sent by us) -> the same request again with the proof. The server only verifies the transfer on-chain.
 * The payment is settled on the network named in the challenge (mainnet in production), whatever NETWORK
 * the token is created on. Returns the answer, or null in DRY_RUN once the payment is signed.
 */
async function postWithX402(baseUrl, path, payload, key, wallet) {
  const url = `${baseUrl}${path}`
  const request = { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }

  const first = await fetch(url, request)
  if (first.status !== 402) {
    const body = await first.json().catch(() => ({}))
    if (!first.ok) throw new Error(`${first.status} ${JSON.stringify(body.detail || body)}`)
    return body // no payment needed, for example the free testnet
  }

  const challenge = JSON.parse(Buffer.from(first.headers.get('payment-required'), 'base64').toString())
  const offer = challenge.accepts[0]
  const cspr = Number(BigInt(offer.amount)) / 1e9
  const usd = Number(offer.extra.usdPrice)
  const chainName = offer.network.split(':')[1]
  const paymentNode = chainName === 'casper' ? NODES.mainnet : NODES.testnet
  console.log(`x402 ${path}: ${cspr.toFixed(2)} CSPR (about $${usd}) on ${chainName} to ${offer.payTo.slice(0, 12)}...`)
  if (usd > MAX_X402_USD) throw new Error(`price $${usd} is above MAX_X402_USD=${MAX_X402_USD}`)

  const balance = await balanceCspr(paymentNode, wallet)
  if (balance < cspr + 1) throw new Error(`the wallet holds ${balance} CSPR on ${chainName}, it needs about ${cspr + 1}`)

  const deploy = sdk.makeCsprTransferDeploy({
    senderPublicKeyHex: wallet,
    recipientPublicKeyHex: offer.payTo,
    transferAmount: offer.amount,
    chainName,
    memo: String(Date.now()), // the SDK "memo" is the numeric transfer id
    // A node refuses a deploy dated in the future, so a clock that is a few seconds ahead would be rejected
    timestamp: new Date(Date.now() - 60_000).toISOString(),
  })
  deploy.sign(key)
  const deployJson = sdk.Deploy.toJSON(deploy)
  console.log(`payment deploy signed: ${deploy.hash.toHex()}`)
  if (env.DRY_RUN) return null

  await new sdk.RpcClient(new sdk.HttpHandler(paymentNode)).putDeploy(deploy)
  console.log('payment sent, the server is verifying it...')
  const proof = Buffer.from(JSON.stringify({ deployJson, wallet })).toString('base64')
  const paid = await fetch(url, { ...request, headers: { ...request.headers, 'PAYMENT-SIGNATURE': proof } })
  const result = await paid.json().catch(() => ({}))
  if (!paid.ok) {
    throw new Error(`${paid.status} ${JSON.stringify(result.detail || result)} (the payment is not lost: repeat the request with the same PAYMENT-SIGNATURE)`)
  }
  return result
}

async function main() {
  if (!env.CASPER_KEY_PEM) throw new Error('Set CASPER_KEY_PEM to the path of your PEM private key')
  if (!NODES[NETWORK]) throw new Error('NETWORK must be testnet or mainnet')

  const key = loadKey(env.CASPER_KEY_PEM)
  const sender = key.publicKey.toHex()
  console.log(`network: ${NETWORK}\nwallet:  ${sender}`)

  // 0) the logo: generated and paid with x402 (LOGO_PROMPT) or an existing public image (LOGO_URL)
  let logoUrl = env.LOGO_URL
  if (env.LOGO_PROMPT) {
    const image = await postWithX402(X402_API, '/api/v1/agent/generate/image', { prompt: env.LOGO_PROMPT, wallet: sender }, key, sender)
    if (image) {
      logoUrl = image.url
      console.log(`logo generated: ${logoUrl}`)
    }
  }
  if (!logoUrl) throw new Error('Set LOGO_PROMPT (generated and paid with x402) or LOGO_URL (a public https image)')

  // 1) ask the API for the unsigned transaction (it checks the rules and the balance and uploads the logo).
  //    On mainnet it first answers 402: the service fee is paid with x402 as well.
  const created = await postWithX402(API, '/api/v1/agent/create-token', {
    network: NETWORK,
    sender,
    name: env.TOKEN_NAME || 'Agent Football Coin',
    symbol: env.TOKEN_SYMBOL || 'AGFC',
    description: env.TOKEN_DESCRIPTION || 'A football token created by an AI agent through the TrappistAI API',
    projectUri: env.PROJECT_URI,
    logoUrl,
    initialBuy: env.INITIAL_BUY || '1000',
    callbackUrl: env.CALLBACK_URL, // optional: we call this URL when the token is created
  }, key, sender)
  if (!created) return console.log('DRY_RUN set: the service fee was signed but not sent')
  console.log('cost (CSPR):', created.costCspr, '| balance:', created.balanceCspr)
  if (created.serviceFee) console.log(`service fee paid: ${created.serviceFee.cspr} CSPR ($${created.serviceFee.usd})`)
  for (const warning of created.warnings) console.log('warning:', warning)

  // 2) check what we are about to sign, then sign locally
  const tx = sdk.Transaction.fromJSON(created.transaction)
  if (tx.chainName !== created.chainName) throw new Error(`unexpected chain ${tx.chainName}`)
  if (tx.initiatorAddr.publicKey.toHex() !== sender) throw new Error('the transaction was not built for this wallet')
  tx.sign(key)
  console.log(`signed ${created.txHash}`)

  if (env.DRY_RUN) return console.log('DRY_RUN set: not sending the transaction')

  // 3) send it to a Casper node: this is where Ghostminter is paid
  const node = new sdk.RpcClient(new sdk.HttpHandler(NODES[NETWORK]))
  await node.putTransaction(tx)
  console.log('sent to the node, waiting for execution...')

  // 4) poll the status
  const statusUrl = created.next.status
  for (let i = 0; i < 60; i++) {
    await new Promise((r) => setTimeout(r, 5000))
    const status = await api(statusUrl)
    process.stdout.write(`  [${i + 1}] ${status.state}${status.indexed === false ? ' (not indexed yet)' : ''}\n`)
    if (status.state === 'failed') throw new Error(`creation failed: ${status.error}`)
    if (status.state === 'succeeded' && status.indexed) {
      console.log(`\nToken created: ${status.name} (${status.symbol})\n${status.ghostminterUrl}\n${status.explorerUrl}`)
      return
    }
  }
  throw new Error('timed out, check the status URL again later')
}

main().catch((err) => {
  console.error('error:', err.message)
  process.exit(1)
})
