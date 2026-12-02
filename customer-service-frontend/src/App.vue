<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import * as PIXI from 'pixi.js'

// pixi-live2d-display-lipsyncpatch 需要在全局拿到 PIXI
window.PIXI = PIXI
import { Live2DModel } from 'pixi-live2d-display-lipsyncpatch'

/* ═══════════════════════════════════════════════════════════════════════
   Live2D 数字人
   ═══════════════════════════════════════════════════════════════════════ */
const live2dContainerRef = ref(null)
const live2dReady = ref(false)
const live2dError = ref('')
let pixiApp = null
let live2dModel = null

// ★ 用于固定模型尺寸和缩放逻辑
let modelOriginalWidth = 0
let modelOriginalHeight = 0
let resizeTimer = null

// TTS 队列（每收到一条 bot_text，异步合成一段音频后串行播放）
let ttsQueue = []
let ttsPlaying = false
let ttsGeneration = 0

// ★ resize 防抖处理
function handleResize() {
  clearTimeout(resizeTimer)
  resizeTimer = setTimeout(fitLive2DModel, 100)
}

async function initLive2D() {
  if (!live2dContainerRef.value) return
  try {
    pixiApp = new PIXI.Application({
      resizeTo: live2dContainerRef.value,
      backgroundAlpha: 0,
      antialias: true,
    })
    live2dContainerRef.value.appendChild(pixiApp.view)

    // 请替换为你本地的模型路径或 CDN
    const modelUrl = '/live2d/haru/Haru.model3.json'
    live2dModel = await Live2DModel.from(modelUrl)
    pixiApp.stage.addChild(live2dModel)

    // ★ 1. 记录模型的真实原始尺寸，防止 resize 时倍数叠加
    modelOriginalWidth = live2dModel.width
    modelOriginalHeight = live2dModel.height

    setTimeout(fitLive2DModel, 100)

    // ★ 2. 挂载防抖的 resize 监听
    window.addEventListener('resize', handleResize)

    live2dReady.value = true
    live2dError.value = ''
  } catch (err) {
    console.error('Live2D 初始化失败:', err)
    live2dError.value = '数字人模型加载失败'
    live2dReady.value = false
  }
}

// ★ 修复后的固定缩放逻辑
function fitLive2DModel() {
  if (!live2dModel || !live2dContainerRef.value || !modelOriginalWidth) return
  const { clientWidth: w, clientHeight: h } = live2dContainerRef.value

  // 1. 仅基于宽度等比例缩放，彻底消除因窗口变形导致的突变
  // 这里设定 1.15。如果你觉得不够大就改大（如 1.25），太大就改小（如 1.05）
  const scale = (w / modelOriginalWidth) * 1.5
  live2dModel.scale.set(scale)

  // 2. 基础居中计算
  live2dModel.x = (w - modelOriginalWidth * scale) / 2
  live2dModel.y = (h - modelOriginalHeight * scale) / 2

  // 3. 位置微调（因为模型画布通常有留白，导致视觉偏右下）
  // 你可以根据实际视觉调整这两个系数，比如改成 0.15 和 0.1
  live2dModel.x -= w * 0.05
  live2dModel.y += h * 0.50
}

/* ── TTS 队列 ───────────────────────────────────────────────────────── */
function interruptTTS() {
  ttsGeneration++
  ttsQueue = []
  ttsPlaying = false
  live2dStopSpeak()
}

function enqueueTTS(text) {
  if (!text) return
  ttsQueue.push(text)
  if (!ttsPlaying) processTTSQueue()
}

async function processTTSQueue() {
  if (ttsPlaying || ttsQueue.length === 0) return
  ttsPlaying = true
  const myGen = ttsGeneration
  try {
    while (ttsQueue.length > 0 && myGen === ttsGeneration) {
      const text = ttsQueue.shift()
      try {
        // 相对路径，与 /api/chat 一致。若你的 TTS 是独立服务，改成 http://localhost:18082/api/tts
        const res = await fetch('/api/tts', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text }),
        })
        if (myGen !== ttsGeneration) return
        if (!res.ok) throw new Error(`TTS 合成失败: ${res.status}`)
        const blob = await res.blob()
        if (myGen !== ttsGeneration) return
        const audioUrl = URL.createObjectURL(blob)
        try {
          await live2dSpeak(audioUrl)
        } finally {
          URL.revokeObjectURL(audioUrl)
        }
      } catch (e) {
        if (myGen === ttsGeneration) console.error('[tts]', e)
      }
    }
  } finally {
    // ★ 保证即使在异常/提前 return 时也能正确释放队列状态
    if (myGen === ttsGeneration) ttsPlaying = false
  }
}

/* ═══════════════════════════════════════════════════════════════════════
   ★ 核心修复：
   pixi-live2d-display-lipsyncpatch 的 live2dModel.speak() 在音频播完后
   不一定会 resolve，导致 TTS 队列 await 死锁（只有第一条被播报）。
   解决方案：先用 <audio> 探测音频真实时长，然后按「音频时长」推进队列。
   ═══════════════════════════════════════════════════════════════════════ */
function getAudioDurationSafe(audioUrl, fallback = 3) {
  return new Promise((resolve) => {
    const audio = document.createElement('audio')
    audio.preload = 'metadata'
    audio.crossOrigin = 'anonymous'
    let settled = false
    const finish = (d) => {
      if (settled) return
      settled = true
      try {
        audio.removeAttribute('src')
        audio.load()
      } catch (_) { /* ignore */ }
      resolve(d)
    }
    audio.addEventListener('loadedmetadata', () => {
      const d =
        Number.isFinite(audio.duration) && audio.duration > 0
          ? audio.duration
          : fallback
      finish(d)
    }, { once: true })
    audio.addEventListener('error', () => finish(fallback), { once: true })
    audio.src = audioUrl
    // 兜底：2 秒内拿不到元数据就按 fallback 处理
    setTimeout(() => finish(fallback), 2000)
  })
}

async function live2dSpeak(audioUrl) {
  if (!live2dModel) return

  // 1. 探测音频真实时长
  const duration = await getAudioDurationSafe(audioUrl, 3)

  // 2. 触发 Live2D 口型播报（不 await 其 Promise，避免 lipsyncpatch 版本卡住）
  Promise.resolve()
    .then(() =>
      live2dModel.speak(audioUrl, {
        volume: 1.0,
        crossOrigin: 'anonymous',
      })
    )
    .catch((err) => console.warn('[tts] live2d speak error:', err))

  // 3. 用音频时长推进队列（+200ms 缓冲），确保每条都完整播完再进入下一条
  await new Promise((r) => setTimeout(r, duration * 1000 + 200))
}

function live2dStopSpeak() {
  try { live2dModel?.stopSpeaking() } catch (_) { /* ignore */ }
}

function teardownLive2D() {
  window.removeEventListener('resize', handleResize)
  clearTimeout(resizeTimer)
  if (pixiApp) {
    try { pixiApp.destroy(true) } catch (_) { /* ignore */ }
  }
  pixiApp = null
  live2dModel = null
  modelOriginalWidth = 0
  modelOriginalHeight = 0
}

/* ═══════════════════════════════════════════════════════════════════════
   业务 / 聊天
   ═══════════════════════════════════════════════════════════════════════ */
const senderId = ref('u1001')
const draftMessage = ref('')
// 进行中的请求数：只用于显示"正在输入"提示，不再作为互斥锁拦截发送
const pendingCount = ref(0)
const isSending = computed(() => pendingCount.value > 0)
const errorMessage = ref('')
const messages = ref([])
const messagesContainer = ref(null)
const loadedHistoryCount = ref(0)
const currentPageDividerInserted = ref(false)

const orders = ref([])
const products = ref([])
const isLoadingSidebar = ref(false)
const sidebarError = ref('')
const activeTab = ref('orders')

const copyState = ref({})

// ── 聊天 WebSocket ──────────────────────────────────────────────────
const wsState = ref('idle') // idle | connecting | open | closed | error
let chatSocket = null
// 支持连续发送：一个 messageId 对应一个待解除的 Promise，彼此独立互不取消
const pendingTurns = new Map() // messageId -> { resolve, reject }

function clearTranscriptQueue() {
  ttsQueue = []
}

/* ── Canvas 粒子背景系统 ───────────────────────────────────────────── */
const bgCanvas = ref(null)
let animFrameId = null
let bgParticles = []
const BG_PARTICLE_COUNT = 80
const BG_CONNECT_DIST = 150
const BG_MOUSE_RADIUS = 180
const bgMouse = { x: null, y: null }

function createBgParticles(w, h) {
  const palette = [
    [13, 148, 136], [20, 184, 166], [245, 158, 11],
    [217, 119, 6], [2, 132, 199], [56, 189, 248],
  ]
  bgParticles = Array.from({ length: BG_PARTICLE_COUNT }, () => {
    const color = palette[Math.floor(Math.random() * palette.length)]
    return {
      x: Math.random() * w, y: Math.random() * h,
      size: Math.random() * 2.5 + 1,
      vx: (Math.random() - 0.5) * 0.35,
      vy: (Math.random() - 0.5) * 0.35,
      color, opacity: Math.random() * 0.45 + 0.12,
      phase: Math.random() * Math.PI * 2,
      pulse: Math.random() * 0.015 + 0.005,
    }
  })
}

function animateBg(ctx, w, h, time) {
  ctx.clearRect(0, 0, w, h)

  for (const p of bgParticles) {
    p.x += p.vx + Math.sin(time * 0.001 + p.phase) * 0.25
    p.y += p.vy + Math.cos(time * 0.001 + p.phase + 1) * 0.25

    if (bgMouse.x !== null) {
      const dx = p.x - bgMouse.x, dy = p.y - bgMouse.y
      const dist = Math.hypot(dx, dy)
      if (dist < BG_MOUSE_RADIUS) {
        const force = (BG_MOUSE_RADIUS - dist) / BG_MOUSE_RADIUS
        p.x += (dx / dist) * force * 0.7
        p.y += (dy / dist) * force * 0.7
      }
    }

    if (p.x < -20) p.x = w + 20; if (p.x > w + 20) p.x = -20
    if (p.y < -20) p.y = h + 20; if (p.y > h + 20) p.y = -20
  }

  // 连线
  ctx.lineWidth = 0.5
  for (let i = 0; i < bgParticles.length; i++) {
    for (let j = i + 1; j < bgParticles.length; j++) {
      const dx = bgParticles[i].x - bgParticles[j].x
      const dy = bgParticles[i].y - bgParticles[j].y
      const dist = Math.hypot(dx, dy)
      if (dist < BG_CONNECT_DIST) {
        const alpha = (1 - dist / BG_CONNECT_DIST) * 0.1
        ctx.strokeStyle = `rgba(13,148,136,${alpha})`
        ctx.beginPath()
        ctx.moveTo(bgParticles[i].x, bgParticles[i].y)
        ctx.lineTo(bgParticles[j].x, bgParticles[j].y)
        ctx.stroke()
      }
    }
  }

  // 粒子光晕
  for (const p of bgParticles) {
    const pulse = 1 + Math.sin(time * p.pulse + p.phase) * 0.25
    const r = p.size * pulse
    const [cr, cg, cb] = p.color

    ctx.beginPath()
    ctx.arc(p.x, p.y, r * 2.5, 0, Math.PI * 2)
    ctx.fillStyle = `rgba(${cr},${cg},${cb},${p.opacity * 0.08})`
    ctx.fill()

    ctx.beginPath()
    ctx.arc(p.x, p.y, r, 0, Math.PI * 2)
    ctx.fillStyle = `rgba(${cr},${cg},${cb},${p.opacity * 0.7})`
    ctx.fill()
  }
}

function initBg() {
  const canvas = bgCanvas.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')

  const resize = () => {
    canvas.width = window.innerWidth
    canvas.height = window.innerHeight
    createBgParticles(canvas.width, canvas.height)
  }
  resize()
  window.addEventListener('resize', resize)

  const onMouseMove = (e) => { bgMouse.x = e.clientX; bgMouse.y = e.clientY }
  const onMouseLeave = () => { bgMouse.x = null; bgMouse.y = null }
  document.addEventListener('mousemove', onMouseMove)
  document.addEventListener('mouseleave', onMouseLeave)

  const loop = (time) => {
    animateBg(ctx, canvas.width, canvas.height, time)
    animFrameId = requestAnimationFrame(loop)
  }
  animFrameId = requestAnimationFrame(loop)

  canvas._cleanup = () => {
    cancelAnimationFrame(animFrameId)
    window.removeEventListener('resize', resize)
    document.removeEventListener('mousemove', onMouseMove)
    document.removeEventListener('mouseleave', onMouseLeave)
  }
}

// ── 客服 / 用户配置 ──────────────────────────────────────────────────
const customerService = {
  name: '小雨',
  title: '金牌客服',
  avatar: 'https://1234study.oss-cn-shenzhen.aliyuncs.com/%E5%AE%A2%E6%9C%8D.png',
  status: '在线'
}

const userProfile = {
  name: '你',
  avatar: 'https://api.dicebear.com/7.x/avataaars/svg?seed=user&backgroundColor=c0aede'
}

const turns = computed(() => {
  const result = []
  let currentTurn = null
  let turnIndex = 0

  for (const message of messages.value) {
    if (message.type === 'divider') {
      if (currentTurn) {
        result.push(currentTurn)
        currentTurn = null
      }
      result.push({ type: 'divider', text: message.text })
      continue
    }

    if (message.role === 'user') {
      if (currentTurn) result.push(currentTurn)
      turnIndex++
      currentTurn = {
        type: 'turn',
        id: `turn-${turnIndex}`,
        index: turnIndex,
        userMessage: message,
        botMessages: []
      }
    } else if (message.role === 'bot') {
      if (!currentTurn) {
        turnIndex++
        currentTurn = {
          type: 'turn',
          id: `turn-${turnIndex}`,
          index: turnIndex,
          userMessage: null,
          botMessages: []
        }
      }
      currentTurn.botMessages.push(message)
    }
  }

  if (currentTurn) result.push(currentTurn)
  return result
})

const chatEndpoint = computed(() => '/api/chat')
const chatHistoryEndpoint = computed(
  () => `/api/chat/history?sender_id=${encodeURIComponent(senderId.value.trim())}`
)
const commerceOrdersEndpoint = computed(
  () => `/commerce/users/${encodeURIComponent(senderId.value.trim())}/orders`
)
const commerceProductsEndpoint = computed(
  () => `/commerce/users/${encodeURIComponent(senderId.value.trim())}/products`
)

function createBaseMessage(role) {
  return { id: crypto.randomUUID(), role, buttons: [] }
}

function insertCurrentPageDividerIfNeeded() {
  if (currentPageDividerInserted.value || loadedHistoryCount.value === 0) return
  appendMessage('divider', { text: '以上为历史消息' })
  currentPageDividerInserted.value = true
}

function appendUserText(text) {
  insertCurrentPageDividerIfNeeded()
  messages.value.push({ ...createBaseMessage('user'), type: 'text', text })
}

function appendUserObject(objectType, payload) {
  insertCurrentPageDividerIfNeeded()
  messages.value.push({ ...createBaseMessage('user'), type: 'object', objectType, payload })
}

// ★ 统一处理消息挂载及 TTS 语音触发：遍历全部 bot 消息，按顺序入队
function appendBotMessages(botMessages, { speak = false } = {}) {
  if (!Array.isArray(botMessages)) return
  for (const message of botMessages) {
    if (!message) continue
    appendMessage('bot', message)
    if (speak && message?.text) {
      enqueueTTS(message.text)
    }
  }
}

function appendMessage(role, message) {
  if (role === 'divider') {
    messages.value.push({
      ...createBaseMessage('divider'),
      type: 'divider',
      text: message.text ?? '以上为历史消息',
    })
    return
  }

  if (message.object) {
    messages.value.push({
      ...createBaseMessage(role),
      type: 'object',
      objectType: message.object.type,
      payload: message.object,
    })
  } else {
    messages.value.push({
      ...createBaseMessage(role),
      type: 'text',
      text: message.text ?? '',
      suggestions: message.suggestions ?? null,
    })
  }
}

function setHistoryMessages(historyMessages) {
  messages.value = []
  currentPageDividerInserted.value = false
  for (const message of historyMessages) {
    if (message.role === 'divider') continue
    const role = ['user', 'bot'].includes(message.role) ? message.role : 'bot'
    appendMessage(role, message)
  }
  loadedHistoryCount.value = messages.value.length
}

async function scrollToBottom() {
  await nextTick()
  const container = messagesContainer.value
  if (!container) return
  container.scrollTop = container.scrollHeight
}

watch(() => messages.value.length, async () => { await scrollToBottom() })

function resetConversation() {
  messages.value = []
  loadedHistoryCount.value = 0
  currentPageDividerInserted.value = false
  errorMessage.value = ''
  interruptTTS()
}

function formatAmount(amount) {
  const numericAmount = Number(amount)
  if (Number.isNaN(numericAmount)) return '￥0.00'
  return `￥${numericAmount.toFixed(2)}`
}

const ORDER_STATUS_CLASS = {
  '待发货': 'status-warning',
  '待揽收': 'status-warning',
  '运输中': 'status-info',
  '派送中': 'status-info',
  '已完成': 'status-success',
  '已签收': 'status-success',
  '已取消': 'status-muted',
  '退款中': 'status-danger',
  '已退款': 'status-muted',
}
function getStatusClass(status) { return ORDER_STATUS_CLASS[status] || 'status-muted' }

function formatProductSummary(product) {
  if (product.description) return product.description
  if (product.attributes?.price) return `商品价格：${formatAmount(product.attributes.price)}`
  return '商品信息'
}

function getObjectTitle(message) {
  const payload = message.payload ?? {}
  if (payload.title) return payload.title
  return message.objectType === 'order' ? '订单对象' : '商品对象'
}

function getObjectIdentifier(message) {
  const payload = message.payload ?? {}
  const id = payload.order_id ?? payload.product_id ?? payload.id
  const label = message.objectType === 'order' ? '订单号' : '商品号'
  return id ? `${label}：${id}` : label
}

function getObjectSummary(message) {
  const payload = message.payload ?? {}
  if (message.objectType === 'order') {
    const status = payload.status ?? payload.attributes?.status
    return status ? `订单状态：${status}` : '订单'
  }
  return formatProductSummary(payload)
}

function getObjectAmount(message) {
  const payload = message.payload ?? {}
  const amount = message.objectType === 'order'
    ? payload.amount ?? payload.attributes?.amount
    : payload.price ?? payload.attributes?.price
  return formatAmount(amount)
}

async function fetchSidebarData() {
  const currentSenderId = senderId.value.trim()
  orders.value = []
  products.value = []
  sidebarError.value = ''
  if (!currentSenderId) return

  isLoadingSidebar.value = true
  try {
    const [ordersResponse, productsResponse] = await Promise.all([
      fetch(commerceOrdersEndpoint.value),
      fetch(commerceProductsEndpoint.value),
    ])
    const [ordersPayload, productsPayload] = await Promise.all([
      ordersResponse.json(),
      productsResponse.json(),
    ])
    if (!ordersResponse.ok) throw new Error(ordersPayload.detail || '加载订单列表失败。')
    if (!productsResponse.ok) throw new Error(productsPayload.detail || '加载商品列表失败。')

    orders.value = Array.isArray(ordersPayload?.data?.orders) ? ordersPayload.data.orders : []
    products.value = Array.isArray(productsPayload?.data?.products) ? productsPayload.data.products : []
  } catch (error) {
    sidebarError.value = error instanceof Error ? error.message : '加载右侧列表失败。'
  } finally {
    isLoadingSidebar.value = false
  }
}

async function fetchChatHistory() {
  const currentSenderId = senderId.value.trim()
  if (!currentSenderId) { messages.value = []; return }

  try {
    const response = await fetch(chatHistoryEndpoint.value)
    const data = await response.json()
    if (!response.ok) throw new Error(data.detail || '加载历史消息失败。')
    if (currentSenderId === senderId.value.trim()) {
      setHistoryMessages(Array.isArray(data?.messages) ? data.messages : [])
    }
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '加载历史消息失败。'
  }
}

async function sendPayload(payload) {
  // 不再用 isSending 做互斥：多条消息可以同时发出，各自独立等待各自的回复。
  // pendingCount 只用来控制"正在输入"提示的显示。
  errorMessage.value = ''
  pendingCount.value++
  try {
    if (payload && payload.text && !payload.object) {
      if (!chatSocket || chatSocket.readyState !== WebSocket.OPEN) {
        await sendPayloadHttp(payload)
      } else {
        const messageId = crypto.randomUUID()
        await sendOverSocket(payload.text, messageId)
      }
    } else {
      await sendPayloadHttp(payload)
    }
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '请求失败。'
  } finally {
    pendingCount.value--
  }
}

async function sendPayloadHttp(payload) {
  const response = await fetch(chatEndpoint.value, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ sender_id: senderId.value.trim(), ...payload }),
  })
  const data = await response.json()
  if (!response.ok) throw new Error(data.detail || '请求失败。')
  // ★ 增加 { speak: true }，使 HTTP 请求返回的 bot 消息也会触发语音
  appendBotMessages(data.messages ?? [], { speak: true })
}

async function sendSuggestion(text) {
  appendUserText(text)
  await sendPayload({ text })
}

async function sendQuickText(text) {
  draftMessage.value = text
  await sendTextMessage()
}

async function sendTextMessage() {
  const text = draftMessage.value.trim()
  const currentSenderId = senderId.value.trim()
  if (!currentSenderId) { errorMessage.value = '请先输入 sender_id。'; return }
  if (!text) return
  draftMessage.value = ''
  appendUserText(text)
  await sendPayload({ text })
}

async function sendOrder(order) {
  if (!senderId.value.trim()) { errorMessage.value = '请先输入 sender_id。'; return }
  appendUserObject('order', { ...order })
  await sendPayload({
    object: {
      type: 'order',
      id: order.order_id,
      title: order.title,
      attributes: {
        status: order.status,
        amount: order.amount,
        created_at: order.created_at,
        cover_url: order.cover_url,
      },
    },
  })
}

async function sendProduct(product) {
  if (!senderId.value.trim()) { errorMessage.value = '请先输入 sender_id。'; return }
  appendUserObject('product', { ...product })
  await sendPayload({
    object: {
      type: 'product',
      id: product.product_id,
      title: product.title,
      attributes: {
        price: product.price,
        cover_url: product.cover_url,
        description: product.description,
      },
    },
  })
}

watch(
  () => senderId.value.trim(),
  async (value, previousValue) => {
    if (value === previousValue) return
    resetConversation()
    if (!value) { orders.value = []; products.value = []; return }
    await Promise.all([fetchSidebarData(), fetchChatHistory()])
  }
)

onMounted(async () => {
  initBg()
  initLive2D()
  openChatSocket()
  await Promise.all([fetchSidebarData(), fetchChatHistory()])
})

onUnmounted(() => {
  if (bgCanvas.value?._cleanup) bgCanvas.value._cleanup()
  interruptTTS()
  teardownLive2D()
  closeChatSocket()
})

/* ── 聊天 WebSocket 通信 ───────────────────────────────────────────── */
function openChatSocket() {
  if (chatSocket && (chatSocket.readyState === WebSocket.OPEN || chatSocket.readyState === WebSocket.CONNECTING)) return
  const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
  const url = `${proto}://${window.location.host}/ws/avatar/chat`
  wsState.value = 'connecting'

  let socket
  try { socket = new WebSocket(url) }
  catch (e) { console.error('open chat socket failed:', e); wsState.value = 'error'; return }
  socket.binaryType = 'arraybuffer'
  chatSocket = socket

  socket.addEventListener('open', () => {
    wsState.value = 'open'
    console.log('[chat-ws] opened')
  })
  socket.addEventListener('message', (event) => {
    if (typeof event.data === 'string') handleSocketJson(event.data)
    // 二进制 PCM 帧：改用 Live2D + /api/tts 后不再需要本地播放，直接忽略
  })
  socket.addEventListener('error', (e) => {
    console.error('[chat-ws] error:', e)
    wsState.value = 'error'
  })
  socket.addEventListener('close', () => {
    wsState.value = 'closed'
    console.log('[chat-ws] closed')
    rejectAllPendingTurns(new Error('connection closed'))
    chatSocket = null
  })
}

function closeChatSocket() {
  rejectAllPendingTurns(new Error('socket closing'))
  if (chatSocket) {
    try { chatSocket.close() } catch (_) { /* ignore */ }
    chatSocket = null
  }
  wsState.value = 'idle'
}

// 连接关闭时解除所有还在等待的轮次；单条失败由 message_id 精确解除
function rejectAllPendingTurns(err) {
  for (const pending of pendingTurns.values()) {
    try { pending.reject(err) } catch (_) { /* ignore */ }
  }
  pendingTurns.clear()
}

function handleSocketJson(raw) {
  let payload
  try { payload = JSON.parse(raw) }
  catch (e) { console.warn('ws JSON parse failed:', raw); return }

  switch (payload.type) {
    case 'user_ack':
      break
    case 'bot_text':
      // ★ 支持 payload.messages 数组（若后端一次性推多条），也兼容单条 text/object 格式
      if (Array.isArray(payload.messages) && payload.messages.length > 0) {
        appendBotMessages(payload.messages, { speak: true })
      } else {
        appendBotMessages(
          [{ text: payload.text || '', object: payload.object || null }],
          { speak: true }
        )
      }
      break
    case 'audio_start':
    case 'audio_end':
      // 不再需要处理 PCM 音频流
      break
    case 'turn_end':
      // 按 message_id 精确解除对应轮次；连续发送时多条请求互不干扰
      {
        const pending = payload.message_id ? pendingTurns.get(payload.message_id) : null
        if (pending) {
          pendingTurns.delete(payload.message_id)
          pending.resolve()
        }
      }
      break
    case 'interrupt':
      interruptTTS()
      break
    case 'error':
      errorMessage.value = payload.message || '数字人对话出错'
      // 有 message_id 就只失败这一条；没有则失败全部（兼容旧后端）
      {
        const id = payload.message_id
        const pending = id ? pendingTurns.get(id) : null
        if (pending) {
          pendingTurns.delete(id)
          try { pending.reject(new Error(payload.message || 'server error')) } catch (_) { /* ignore */ }
        } else if (!id) {
          rejectAllPendingTurns(new Error(payload.message || 'server error'))
        }
      }
      break
    default:
      console.debug('unknown ws message:', payload)
  }
}

function sendOverSocket(text, messageId) {
  return new Promise((resolve, reject) => {
    if (!chatSocket || chatSocket.readyState !== WebSocket.OPEN) {
      reject(new Error('聊天通道未连接'))
      return
    }
    // 只打断当前语音播报，不再取消上一条请求的等待（它们各等各的 turn_end）
    interruptTTS()
    pendingTurns.set(messageId, { resolve, reject })
    try {
      chatSocket.send(JSON.stringify({
        type: 'user_text',
        sender_id: senderId.value.trim(),
        text,
        message_id: messageId,
      }))
    } catch (e) {
      pendingTurns.delete(messageId)
      reject(e)
    }
  })
}

async function copyText(text, key) {
  if (!text || !key) return
  try {
    await navigator.clipboard.writeText(text)
    copyState.value[key] = true
    setTimeout(() => { copyState.value[key] = false }, 1800)
  } catch (error) {
    console.error('Copy failed:', error)
  }
}
</script>

<template>
  <div class="app-shell">
    <canvas ref="bgCanvas" class="bg-canvas"></canvas>
    <div class="workspace">
      <div class="chat-card">
        <header class="chat-header">
          <div class="header-content">
            <div class="header-info">
              <h1>电商客服系统</h1>
              <div class="service-info">
                <div class="service-avatar-wrapper">
                  <img :src="customerService.avatar" class="service-avatar" />
                  <span class="status-indicator"></span>
                </div>
                <div class="service-details">
                  <span class="service-name">{{ customerService.name }}</span>
                  <span class="service-status">{{ customerService.status }}</span>
                </div>
              </div>
            </div>
            <button type="button" class="clear-button" title="清空对话" @click="resetConversation">
              <span>🔄</span>
              <span>新对话</span>
            </button>
          </div>
        </header>

        <div class="chat-body">
          <aside class="chat-aside">
        <section class="controls">
          <label class="field">
            <span>sender_id</span>
            <div class="field-row">
              <input v-model="senderId" type="text" placeholder="u1001" />
              <button
                type="button"
                class="secondary-button"
                :disabled="isLoadingSidebar"
                @click="fetchSidebarData"
              >
                {{ isLoadingSidebar ? '加载中...' : '刷新对象列表' }}
              </button>
            </div>
          </label>
        </section>

        <section class="avatar-stage">
          <div class="avatar-stage-header">
            <span class="avatar-stage-title">数字人</span>
            <span class="avatar-stage-status" :class="`avatar-status-${live2dReady ? 'ready' : (live2dError ? 'error' : 'connecting')}`">
              <template v-if="live2dReady">模型已就绪</template>
              <template v-else-if="live2dError">模型加载失败</template>
              <template v-else>模型加载中…</template>
            </span>
            <span class="avatar-stage-status" :class="`avatar-status-${wsState === 'open' ? 'ready' : (wsState === 'connecting' ? 'connecting' : 'error')}`">
              <template v-if="wsState === 'open'">聊天通道在线</template>
              <template v-else-if="wsState === 'connecting'">聊天通道连接中…</template>
              <template v-else-if="wsState === 'error'">聊天通道异常</template>
              <template v-else>聊天通道未连</template>
            </span>
          </div>
          <div class="avatar-stage-frame">
            <div ref="live2dContainerRef" class="live2d-canvas-host"></div>
            <div v-if="!live2dReady" class="avatar-placeholder">
              <p v-if="live2dError">{{ live2dError }}</p>
              <p v-else>正在加载数字人模型…</p>
            </div>
          </div>
        </section>
          </aside>

          <main class="chat-main">
        <section ref="messagesContainer" class="messages">
          <div v-if="turns.length === 0" class="welcome">
            <div class="welcome-card">
              <div class="welcome-glow"></div>
              <div class="welcome-avatar-wrapper">
                <img :src="customerService.avatar" class="welcome-avatar" alt="小雨" />
                <span class="welcome-status-pulse"></span>
              </div>
              <h2 class="welcome-greeting">Hi，我是 {{ customerService.name }}</h2>
              <p class="welcome-subtitle">你的专属电商客服，随时为你服务</p>
              <div class="welcome-chips">
                <button
                  v-for="chip in ['我要退款', '查订单状态', '商品推荐', '退换货政策']"
                  :key="chip"
                  type="button"
                  class="welcome-chip"
                  @click="sendQuickText(chip)"
                >{{ chip }}</button>
              </div>
              <p class="welcome-features">
                <span>💬 文字对话</span>
                <span>🔊 语音播报</span>
                <span>📦 订单查询</span>
                <span>🛍️ 商品咨询</span>
              </p>
            </div>
          </div>

          <template v-for="(item, index) in turns" :key="item.id || index">
            <div v-if="item.type === 'divider'" class="history-divider">
              <span>{{ item.text }}</span>
            </div>

            <div v-else class="turn-card" :class="{ 'has-user-message': item.userMessage }">
              <div class="turn-header">
                <span class="turn-badge">Turn {{ item.index }}</span>
                <span class="turn-label">对话轮次</span>
              </div>

              <div v-if="item.userMessage" class="turn-section user-section">
                <div class="section-header">
                  <div class="avatar-wrapper user-avatar">
                    <img :src="userProfile.avatar" class="avatar" />
                  </div>
                  <div class="agent-info">
                    <span class="agent-name">{{ userProfile.name }}</span>
                    <span class="agent-label">用户</span>
                  </div>
                </div>
                <div class="turn-bubble user-bubble">
                  <template v-if="item.userMessage.type === 'object'">
                    <div class="object-card" :class="`object-card-${item.userMessage.objectType}`">
                      <div class="object-card-badge">
                        {{ item.userMessage.objectType === 'order' ? '订单对象' : '商品对象' }}
                      </div>
                      <img
                        v-if="item.userMessage.type === 'object' && item.userMessage.payload.cover_url"
                        :src="item.userMessage.payload.cover_url"
                        :alt="getObjectTitle(item.userMessage)"
                        class="object-card-image"
                        @error="$event.target.style.display='none'"
                      />
                      <div class="object-card-title">{{ getObjectTitle(item.userMessage) }}</div>
                      <div class="object-card-meta">{{ getObjectIdentifier(item.userMessage) }}</div>
                      <div class="object-card-meta">
                        <span v-if="item.userMessage.objectType === 'order' && item.userMessage.payload.status" class="status-badge" :class="getStatusClass(item.userMessage.payload.status)">{{ item.userMessage.payload.status }}</span>
                        <span v-else>{{ getObjectSummary(item.userMessage) }}</span>
                      </div>
                      <div class="object-card-price">{{ getObjectAmount(item.userMessage) }}</div>
                    </div>
                  </template>
                  <template v-else>
                    <div class="user-text-row">
                      <p>{{ item.userMessage.text }}</p>
                      <div class="user-actions">
                        <button type="button" class="copy-button copy-button-on-accent"
                          :class="{ 'copy-done': copyState[`${item.id}-user`] }"
                          :title="copyState[`${item.id}-user`] ? '已复制' : '复制文字'"
                          @click.stop="copyText(item.userMessage.text, `${item.id}-user`)">
                          <span v-if="copyState[`${item.id}-user`]">✓</span>
                          <span v-else>📋</span>
                        </button>
                      </div>
                    </div>
                  </template>
                </div>
              </div>

              <div v-if="item.botMessages.length > 0" class="turn-section bot-section">
                <div class="section-header">
                  <div class="avatar-wrapper service-avatar">
                    <img :src="customerService.avatar" class="avatar" />
                    <span class="status-dot"></span>
                  </div>
                  <div class="agent-info">
                    <span class="agent-name">{{ customerService.name }}</span>
                    <span class="agent-label">{{ customerService.title }}</span>
                  </div>
                </div>
                <div class="bot-messages">
                  <div
                    v-for="(botMsg, msgIndex) in item.botMessages"
                    :key="msgIndex"
                    class="turn-bubble bot-bubble"
                  >
                    <template v-if="botMsg.type === 'object'">
                      <div class="object-card" :class="`object-card-${botMsg.objectType}`">
                        <div class="object-card-badge">
                          {{ botMsg.objectType === 'order' ? '订单对象' : '商品对象' }}
                        </div>
                        <img
                          v-if="botMsg.type === 'object' && botMsg.payload.cover_url"
                          :src="botMsg.payload.cover_url"
                          :alt="getObjectTitle(botMsg)"
                          class="object-card-image"
                          @error="$event.target.style.display='none'"
                        />
                        <div class="object-card-title">{{ getObjectTitle(botMsg) }}</div>
                        <div class="object-card-meta">{{ getObjectIdentifier(botMsg) }}</div>
                        <div class="object-card-meta">
                          <span v-if="botMsg.objectType === 'order' && botMsg.payload.status" class="status-badge" :class="getStatusClass(botMsg.payload.status)">{{ botMsg.payload.status }}</span>
                          <span v-else>{{ getObjectSummary(botMsg) }}</span>
                        </div>
                        <div class="object-card-price">{{ getObjectAmount(botMsg) }}</div>
                      </div>
                    </template>
                    <template v-else>
                      <div class="bot-text-row">
                        <p>{{ botMsg.text }}</p>
                      </div>
                    </template>
                    <div v-if="botMsg.suggestions && botMsg.suggestions.length > 0" class="suggestion-chips">
                      <button
                        v-for="sug in botMsg.suggestions"
                        :key="sug"
                        type="button"
                        class="suggestion-chip"
                        @click.stop="sendSuggestion(sug)"
                      >{{ sug }}</button>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </template>
        </section>

        <div v-if="isSending" class="typing-indicator">
          <div class="typing-avatar">
            <img :src="customerService.avatar" class="avatar-small" alt="小雨" />
          </div>
          <div class="typing-bubble">
            <span class="typing-dots">
              <span></span><span></span><span></span>
            </span>
            <span class="typing-label">小雨正在输入...</span>
          </div>
        </div>

        <p v-if="errorMessage" class="error-message">
          {{ errorMessage }}
        </p>

        <form class="composer" @submit.prevent="sendTextMessage">
          <input
            v-model="draftMessage"
            type="text"
            placeholder="请输入咨询内容..."
          />
          <button type="submit" :disabled="!draftMessage.trim()">
            发送
          </button>
        </form>
          </main>
        </div>
      </div>

      <aside class="sidebar">
        <div class="sidebar-header">
          <h2>业务对象</h2>
        </div>

        <div class="tabs">
          <button
            type="button"
            class="tab-button"
            :class="{ active: activeTab === 'orders' }"
            @click="activeTab = 'orders'"
          >
            订单
          </button>
          <button
            type="button"
            class="tab-button"
            :class="{ active: activeTab === 'products' }"
            @click="activeTab = 'products'"
          >
            商品
          </button>
        </div>

        <p v-if="sidebarError" class="sidebar-error">{{ sidebarError }}</p>

        <div v-if="activeTab === 'orders'" class="sidebar-list">
          <div v-if="!orders.length && !isLoadingSidebar" class="sidebar-empty">
            暂无订单数据
          </div>

          <article v-for="order in orders" :key="order.order_id" class="sidebar-card">
            <div class="card-image-wrapper">
              <img
                v-if="order.cover_url"
                :src="order.cover_url"
                :alt="order.title"
                class="card-image"
                @error="$event.target.style.display='none'"
              />
              <div v-else class="card-image-placeholder">📦</div>
            </div>
            <div class="card-top">
              <div class="card-title">{{ order.title }}</div>
              <div class="card-amount">{{ formatAmount(order.amount) }}</div>
            </div>
            <div class="card-meta">订单号：{{ order.order_id }}</div>
            <div class="card-meta">
              <span class="status-badge" :class="getStatusClass(order.status)">{{ order.status }}</span>
            </div>
            <button
              type="button"
              class="secondary-button full-width"
              @click="sendOrder(order)"
            >
              发送订单
            </button>
          </article>
        </div>

        <div v-else class="sidebar-list">
          <div v-if="!products.length && !isLoadingSidebar" class="sidebar-empty">
            暂无商品数据
          </div>

          <article v-for="product in products" :key="product.product_id" class="sidebar-card">
            <div class="card-image-wrapper">
              <img
                v-if="product.cover_url"
                :src="product.cover_url"
                :alt="product.title"
                class="card-image"
                @error="$event.target.style.display='none'"
              />
              <div v-else class="card-image-placeholder">🛍️</div>
            </div>
            <div class="card-top">
              <div class="card-title">{{ product.title }}</div>
              <div class="card-amount">{{ formatAmount(product.price) }}</div>
            </div>
            <div class="card-meta">商品号：{{ product.product_id }}</div>
            <div class="card-meta">商品信息：最近浏览 / 购买商品</div>
            <button
              type="button"
              class="secondary-button full-width"
              @click="sendProduct(product)"
            >
              发送商品
            </button>
          </article>
        </div>
      </aside>
    </div>
  </div>
</template>

<style scoped>
@import url('https://fonts.googleapis.com/css2?family=Outfit:wght@300..700&family=Zen+Maru+Gothic:wght@400;500;700&display=swap');

:global(*) { box-sizing: border-box; }

:global(:root) {
  --color-bg-deep: #070a14;
  --color-bg-mid: #0c1024;
  --color-bg-surface: #11162b;
  --color-surface: rgba(14, 16, 30, 0.78);
  --color-surface-hover: rgba(20, 22, 38, 0.86);
  --color-surface-dim: rgba(14, 16, 30, 0.60);
  --color-surface-raised: rgba(24, 26, 44, 0.70);
  --color-surface-field: rgba(10, 12, 22, 0.62);
  --color-text-primary: #e6e3dc;
  --color-text-secondary: #9b9790;
  --color-text-muted: #726f68;
  --color-text-inverse: #18171c;
  --color-accent: #2dd4bf;
  --color-accent-strong: #14b8a6;
  --color-accent-soft: rgba(45, 212, 191, 0.10);
  --color-accent-glow: rgba(45, 212, 191, 0.20);
  --color-accent-soft-bg: rgba(45, 212, 191, 0.06);
  --color-warm: #f59e0b;
  --color-warm-strong: #d97706;
  --color-warm-soft: rgba(245, 158, 11, 0.10);
  --color-warm-glow: rgba(245, 158, 11, 0.18);
  --color-warm-soft-bg: rgba(245, 158, 11, 0.05);
  --color-success: #34d399;
  --color-success-soft: rgba(52, 211, 153, 0.12);
  --color-info: #38bdf8;
  --color-info-soft: rgba(56, 189, 248, 0.10);
  --color-danger: #fb7185;
  --color-danger-soft: rgba(251, 113, 133, 0.10);
  --color-border: rgba(255, 255, 255, 0.08);
  --color-border-light: rgba(255, 255, 255, 0.05);
  --color-border-strong: rgba(255, 255, 255, 0.13);
  --radius-sm: 10px;
  --radius-md: 16px;
  --radius-lg: 24px;
  --radius-xl: 28px;
  --radius-full: 9999px;
  --shadow-xs: 0 1px 3px rgba(0, 0, 0, 0.18);
  --shadow-sm: 0 4px 14px rgba(0, 0, 0, 0.22);
  --shadow-md: 0 8px 32px rgba(0, 0, 0, 0.28);
  --shadow-lg: 0 20px 56px rgba(0, 0, 0, 0.35);
  --shadow-glow-teal: 0 0 60px rgba(45, 212, 191, 0.10), 0 0 120px rgba(45, 212, 191, 0.04);
  --shadow-glow-amber: 0 0 50px rgba(245, 158, 11, 0.08), 0 0 100px rgba(245, 158, 11, 0.03);
  --shadow-inner-glow: inset 0 1px 0 rgba(255, 255, 255, 0.04);
  --ease-out-expo: cubic-bezier(0.16, 1, 0.3, 1);
  --ease-out-back: cubic-bezier(0.34, 1.56, 0.64, 1);
  --ease-in-out: cubic-bezier(0.65, 0, 0.35, 1);
  --duration-fast: 150ms;
  --duration-base: 250ms;
  --duration-slow: 400ms;
}

:global(body) {
  margin: 0;
  font-family: "Outfit", "Zen Maru Gothic", "PingFang SC", "Microsoft YaHei", sans-serif;
  background: var(--color-bg-deep);
  color: var(--color-text-primary);
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
}

:global(button),
:global(input) { font: inherit; }

:global(#app) { min-height: 100vh; }

.app-shell {
  min-height: 100vh;
  padding: 24px;
  position: relative;
  overflow: hidden;
  background: linear-gradient(165deg, #070a14 0%, #0c1024 25%, #0a0f1f 50%, #0c1024 75%, #080d1c 100%);
  background-size: 400% 400%;
  animation: bgShift 24s ease-in-out infinite;
}
.app-shell::before {
  content: "";
  position: absolute;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  opacity: 0.028;
  background-image: url("data:image/svg+xml,%3Csvg viewBox='0 0 256 256' xmlns='http://www.w3.org/2000/svg'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.85' numOctaves='4' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E");
}

.bg-canvas {
  position: absolute;
  inset: 0;
  z-index: 0;
  pointer-events: none;
}

.app-shell::after {
  content: "";
  position: absolute;
  border-radius: 50%;
  pointer-events: none;
  z-index: 0;
  width: 820px; height: 820px;
  background: radial-gradient(circle, rgba(13, 148, 136, 0.18) 0%, rgba(20, 184, 166, 0.06) 35%, transparent 70%);
  top: -320px; left: -280px;
  animation: orb1 20s ease-in-out infinite;
}
.workspace::before {
  content: "";
  position: fixed;
  border-radius: 50%;
  pointer-events: none;
  z-index: 0;
  width: 640px; height: 640px;
  background: radial-gradient(circle, rgba(217, 119, 6, 0.13) 0%, rgba(245, 158, 11, 0.05) 40%, transparent 70%);
  bottom: -280px; right: -220px;
  animation: orb2 24s ease-in-out infinite;
}

@keyframes bgShift {
  0%, 100% { background-position: 0% 0%; }
  25% { background-position: 100% 0%; }
  50% { background-position: 100% 100%; }
  75% { background-position: 0% 100%; }
}
@keyframes orb1 {
  0%, 100% { transform: translate(0, 0) scale(1); }
  33% { transform: translate(140px, 90px) scale(1.22); }
  66% { transform: translate(-50px, 150px) scale(0.82); }
}
@keyframes orb2 {
  0%, 100% { transform: translate(0, 0) scale(1); }
  33% { transform: translate(-110px, -70px) scale(1.18); }
  66% { transform: translate(70px, -130px) scale(0.88); }
}

.workspace {
  width: min(1760px, 100%);
  margin: 0 auto;
  display: grid;
  grid-template-columns: minmax(0, 1fr) 370px;
  gap: 22px;
  position: relative;
  z-index: 1;
}

.chat-card,
.sidebar {
  min-height: calc(100vh - 48px);
  height: calc(100vh - 48px);
  background: var(--color-surface);
  backdrop-filter: blur(32px) saturate(1.2);
  -webkit-backdrop-filter: blur(32px) saturate(1.2);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  overflow: hidden;
  transition: border-color var(--duration-slow) var(--ease-in-out), box-shadow var(--duration-slow) var(--ease-in-out);
}
.chat-card {
  display: flex;
  flex-direction: column;
  box-shadow: var(--shadow-glow-teal), var(--shadow-lg), var(--shadow-inner-glow);
}
.chat-card:hover { border-color: rgba(45, 212, 191, 0.15); }

.chat-body {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: stretch;
}
.chat-aside {
  flex-shrink: 0;
  width: 380px;
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--color-border-light);
  background: var(--color-surface-dim);
  overflow-y: auto;
}
.chat-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.sidebar {
  display: flex;
  flex-direction: column;
  box-shadow: var(--shadow-glow-amber), var(--shadow-lg), var(--shadow-inner-glow);
}
.sidebar:hover { border-color: rgba(245, 158, 11, 0.15); }

.chat-header,
.sidebar-header {
  padding: 24px 24px 16px;
  border-bottom: 1px solid var(--color-border-light);
}

.chat-header {
  display: flex;
  justify-content: space-between;
  gap: 20px;
  align-items: center;
}

.header-content {
  display: flex;
  align-items: center;
  gap: 16px;
  width: 100%;
}

.header-info {
  display: flex;
  flex-direction: column;
  gap: 8px;
  flex: 1;
}

.chat-header h1,
.sidebar-header h2 {
  margin: 0;
  font-size: 24px;
  line-height: 1.2;
  letter-spacing: -0.02em;
  background: linear-gradient(135deg, #f0ede6 0%, var(--color-accent) 100%);
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  background-clip: text;
}

.sidebar-header h2 {
  font-size: 22px;
  background: linear-gradient(135deg, #f0ede6 0%, var(--color-warm) 100%);
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  background-clip: text;
}

.chat-header p,
.sidebar-header p {
  margin: 10px 0 0;
  color: var(--color-text-secondary);
}

.service-info {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 8px 16px;
  background: var(--color-surface-raised);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
}

.service-avatar-wrapper { position: relative; flex-shrink: 0; }

.service-avatar {
  width: 48px;
  height: 48px;
  border-radius: 50%;
  object-fit: cover;
  padding: 3px;
  background: conic-gradient(var(--color-success), var(--color-accent), var(--color-warm), var(--color-success));
  animation: avatarSpin 4s linear infinite;
  box-shadow: 0 0 20px var(--color-accent-glow), 0 4px 12px var(--color-success-soft);
}
@keyframes avatarSpin { to { transform: rotate(360deg); } }

.status-indicator {
  position: absolute;
  bottom: 2px;
  right: 2px;
  width: 14px;
  height: 14px;
  background: var(--color-success);
  border: 3px solid #ffffff;
  border-radius: 50%;
  animation: pulse 2s infinite;
}

.service-details { display: flex; flex-direction: column; gap: 2px; }
.service-name { font-size: 15px; font-weight: 600; color: var(--color-text-primary); }
.service-status {
  font-size: 12px;
  color: var(--color-success);
  font-weight: 500;
  display: flex;
  align-items: center;
  gap: 4px;
}
.service-status::before {
  content: '';
  width: 6px;
  height: 6px;
  background: var(--color-success);
  border-radius: 50%;
}

.clear-button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 8px 16px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface-raised);
  color: var(--color-text-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: all var(--duration-base) var(--ease-out-expo);
  white-space: nowrap;
}
.clear-button:hover {
  background: rgba(251, 113, 133, 0.10);
  border-color: var(--color-danger);
  color: var(--color-danger);
  transform: translateY(-1px);
  box-shadow: 0 4px 18px var(--color-danger-soft);
}

.controls {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 12px;
  padding: 16px 18px;
  border-bottom: 1px solid var(--color-border-light);
}

.field { display: flex; flex-direction: column; gap: 6px; }
.field span { color: var(--color-text-secondary); font-size: 13px; font-weight: 500; }
.field-row { display: flex; gap: 12px; }

.field input,
.composer input {
  width: 100%;
  min-width: 0;
  min-height: 46px;
  padding: 11px 14px;
  border: 1px solid var(--color-border-strong);
  border-radius: var(--radius-md);
  background: var(--color-surface-field);
  color: var(--color-text-primary);
  font-size: 15px;
  line-height: 1.4;
  transition: border-color var(--duration-fast) var(--ease-in-out), box-shadow var(--duration-fast) var(--ease-in-out);
}
.field input::placeholder,
.composer input::placeholder { color: var(--color-text-muted); }
.field input:focus,
.composer input:focus {
  outline: none;
  border-color: var(--color-accent);
  box-shadow: 0 0 0 3px var(--color-accent-soft);
}

.avatar-stage {
  padding: 14px 18px 20px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  align-items: stretch;
}
.avatar-stage-header {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  width: 100%;
}
.avatar-stage-header .avatar-stage-title { margin-right: auto; }
.avatar-stage-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-secondary);
  letter-spacing: 0.04em;
}
.avatar-stage-status {
  font-size: 12px;
  padding: 3px 10px;
  border-radius: var(--radius-full);
  background: rgba(148, 163, 184, 0.18);
  color: var(--color-text-secondary);
}
.avatar-status-ready { background: rgba(16, 185, 129, 0.18); color: #10b981; }
.avatar-status-connecting { background: rgba(245, 158, 11, 0.18); color: #f59e0b; }
.avatar-status-error { background: rgba(239, 68, 68, 0.2); color: #f87171; }

.avatar-stage-frame {
  position: relative;
  width: 100%;
  aspect-ratio: 3 / 4;
  border-radius: var(--radius-lg);
  overflow: hidden;
  background:
    radial-gradient(120% 80% at 50% 100%, rgba(13, 148, 136, 0.18), transparent 60%),
    linear-gradient(180deg, #0c1024 0%, #060812 100%);
  border: 1px solid var(--color-border);
  box-shadow: var(--shadow-md);
}

.live2d-canvas-host {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
}
.live2d-canvas-host :deep(canvas) {
  display: block;
  width: 100% !important;
  height: 100% !important;
}

.avatar-placeholder {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  color: var(--color-text-muted);
  font-size: 13px;
  background: rgba(7, 10, 20, 0.7);
  backdrop-filter: blur(4px);
  padding: 16px;
  text-align: center;
}

.messages {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  scrollbar-gutter: stable;
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.turn-card {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 20px 24px;
  background: var(--color-surface-raised);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  transition: all var(--duration-base) var(--ease-out-expo);
  position: relative;
  overflow: hidden;
  animation: msgEnter 0.4s var(--ease-out-back) both;
}
@keyframes msgEnter {
  from { opacity: 0; transform: translateY(24px) scale(0.98); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}
.turn-card::before {
  content: "";
  position: absolute;
  top: 0; left: -100%;
  width: 100%; height: 100%;
  background: linear-gradient(105deg, transparent 40%, rgba(255,255,255,0.04) 50%, transparent 60%);
  transition: left 0.5s ease;
  pointer-events: none;
  z-index: 2;
}
.turn-card:hover::before { left: 100%; }
.turn-card:hover {
  background: var(--color-surface-hover);
  border-color: var(--color-border-strong);
  box-shadow: var(--shadow-md), 0 0 40px rgba(45, 212, 191, 0.04);
  transform: translateY(-2px);
}

.turn-header {
  display: flex;
  align-items: center;
  gap: 10px;
  padding-bottom: 12px;
  border-bottom: 1px dashed var(--color-border);
}

.turn-badge {
  display: inline-flex;
  align-items: center;
  padding: 4px 12px;
  background: linear-gradient(135deg, var(--color-accent), #0d9488);
  color: #ffffff;
  font-size: 12px;
  font-weight: 600;
  border-radius: var(--radius-sm);
  box-shadow: 0 2px 12px var(--color-accent-glow);
}

.turn-label { font-size: 12px; color: var(--color-text-muted); font-weight: 500; }
.turn-section { display: flex; flex-direction: column; gap: 10px; }
.section-header { display: flex; align-items: center; gap: 12px; font-size: 13px; font-weight: 600; }

.avatar-wrapper { position: relative; flex-shrink: 0; }
.avatar {
  width: 42px;
  height: 42px;
  border-radius: 50%;
  object-fit: cover;
  border: 2px solid #e5e7eb;
  background: #f3f4f6;
  transition: all var(--duration-base) var(--ease-out-expo);
}
.user-avatar .avatar {
  border: 3px solid transparent;
  background: linear-gradient(#ffffff, #ffffff) padding-box,
              linear-gradient(135deg, var(--color-info), var(--color-accent)) border-box;
  box-shadow: 0 2px 14px var(--color-info-soft);
}
.service-avatar .avatar {
  border-color: var(--color-success);
  box-shadow: 0 2px 10px var(--color-success-soft);
}

.status-dot {
  position: absolute;
  bottom: 2px;
  right: 2px;
  width: 12px;
  height: 12px;
  background: var(--color-success);
  border: 2px solid #ffffff;
  border-radius: 50%;
  animation: pulse 2s infinite;
}

@keyframes pulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.65; transform: scale(1.12); }
}

.agent-info { display: flex; flex-direction: column; gap: 2px; }
.agent-name { font-size: 15px; font-weight: 600; color: var(--color-text-primary); }
.agent-label { font-size: 12px; color: var(--color-text-muted); font-weight: 500; }
.user-section .agent-name { color: var(--color-info); }
.bot-section .agent-name { color: var(--color-success); }

.turn-bubble { padding: 14px 18px; border-radius: var(--radius-md); max-width: 100%; }
.user-bubble {
  background: linear-gradient(135deg, var(--color-accent), var(--color-accent-strong));
  border: 1px solid transparent;
  color: #ffffff;
  box-shadow: 0 4px 18px var(--color-accent-glow);
  margin-left: auto;
  max-width: 85%;
}
.bot-bubble {
  background: var(--color-surface-field);
  border: 1px solid var(--color-border);
  color: var(--color-text-primary);
  box-shadow: var(--shadow-xs);
}
.bot-messages { display: flex; flex-direction: column; gap: 10px; }
.turn-bubble p {
  margin: 0;
  font-size: 15px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}
.user-bubble p { color: #ffffff; }

.history-divider {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 14px;
  color: var(--color-text-muted);
  font-size: 13px;
  padding: 8px 0;
}
.history-divider::before,
.history-divider::after {
  content: "";
  flex: 1;
  height: 1px;
  background: var(--color-border-strong);
}
.history-divider span {
  padding: 6px 14px;
  border-radius: var(--radius-full);
  background: var(--color-surface-raised);
  border: 1px solid var(--color-border);
  font-size: 12px;
}

.welcome {
  flex-shrink: 0;
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}
.welcome-card {
  position: relative;
  max-width: 480px;
  width: 100%;
  padding: 44px 40px;
  background: var(--color-surface-raised);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  text-align: center;
  box-shadow: var(--shadow-glow-teal), var(--shadow-lg);
  overflow: hidden;
  animation: welcomeFloat 0.6s var(--ease-out-back);
}
@keyframes welcomeFloat {
  from { opacity: 0; transform: translateY(36px) scale(0.94); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}
.welcome-glow {
  position: absolute;
  top: -100px; left: 50%; transform: translateX(-50%);
  width: 350px; height: 350px;
  background: radial-gradient(circle, rgba(45,212,191,0.08) 0%, rgba(45,212,191,0.02) 45%, transparent 70%);
  pointer-events: none;
}
.welcome-avatar-wrapper { position: relative; display: inline-block; margin-bottom: 20px; }
.welcome-avatar {
  width: 88px; height: 88px;
  border-radius: 50%;
  padding: 4px;
  background: conic-gradient(var(--color-success), var(--color-accent), var(--color-warm), var(--color-success));
  animation: avatarSpin 4s linear infinite;
  box-shadow: 0 0 36px var(--color-accent-glow);
}
.welcome-status-pulse {
  position: absolute;
  bottom: 6px; right: 6px;
  width: 18px; height: 18px;
  background: var(--color-success);
  border: 3px solid var(--color-bg-mid);
  border-radius: 50%;
  animation: pulse 2s infinite;
  box-shadow: 0 0 16px rgba(52, 211, 153, 0.4);
}
.welcome-greeting {
  margin: 0 0 8px;
  font-size: 26px;
  font-weight: 700;
  background: linear-gradient(135deg, #f0ede6, var(--color-accent));
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  background-clip: text;
}
.welcome-subtitle { margin: 0 0 28px; color: var(--color-text-secondary); font-size: 15px; }
.welcome-chips { display: flex; flex-wrap: wrap; gap: 10px; justify-content: center; margin-bottom: 28px; }
.welcome-chip {
  padding: 10px 20px;
  border: 1px solid rgba(45, 212, 191, 0.16);
  border-radius: var(--radius-full);
  background: var(--color-accent-soft-bg);
  color: var(--color-accent);
  font-size: 14px;
  font-weight: 500;
  cursor: pointer;
  transition: all var(--duration-base) var(--ease-out-expo);
}
.welcome-chip:hover:not(:disabled) {
  background: var(--color-accent-soft);
  border-color: var(--color-accent);
  transform: translateY(-2px);
  box-shadow: 0 8px 24px var(--color-accent-glow);
}
.welcome-chip:disabled { opacity: 0.4; cursor: not-allowed; }
.welcome-features {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  justify-content: center;
  margin: 0;
  color: var(--color-text-muted);
  font-size: 13px;
}

.typing-indicator {
  flex-shrink: 0;
  display: flex;
  align-items: flex-end;
  gap: 10px;
  padding: 0 20px;
  animation: msgEnter 0.3s var(--ease-out-expo);
}
.avatar-small {
  width: 34px; height: 34px;
  border-radius: 50%;
  object-fit: cover;
  border: 2px solid var(--color-success);
  box-shadow: 0 0 12px rgba(52, 211, 153, 0.25);
}
.typing-bubble {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 18px;
  background: var(--color-surface-raised);
  border: 1px solid var(--color-border);
  border-radius: 20px 20px 20px 6px;
  box-shadow: var(--shadow-sm);
}
.typing-dots { display: flex; gap: 4px; align-items: center; }
.typing-dots span {
  width: 8px; height: 8px;
  border-radius: 50%;
  background: var(--color-accent);
  animation: dotBounce 1.2s ease-in-out infinite;
}
.typing-dots span:nth-child(1) { animation-delay: 0s; }
.typing-dots span:nth-child(2) { animation-delay: 0.2s; }
.typing-dots span:nth-child(3) { animation-delay: 0.4s; }
@keyframes dotBounce {
  0%, 60%, 100% { transform: translateY(0); opacity: 0.3; }
  30% { transform: translateY(-8px); opacity: 1; }
}
.typing-label { font-size: 13px; color: var(--color-text-muted); }

.object-card-price { font-size: 15px; font-weight: 600; }

.status-badge {
  display: inline-flex;
  align-items: center;
  padding: 3px 12px;
  border-radius: var(--radius-full);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.02em;
}
.status-warning { background: var(--color-warm-soft); color: var(--color-warm-strong); border: 1px solid rgba(245, 158, 11, 0.25); }
.status-info { background: var(--color-info-soft); color: var(--color-info); border: 1px solid rgba(56, 189, 248, 0.25); }
.status-success { background: var(--color-success-soft); color: var(--color-success); border: 1px solid rgba(52, 211, 153, 0.25); }
.status-muted { background: rgba(113, 111, 104, 0.12); color: var(--color-text-muted); border: 1px solid rgba(113, 111, 104, 0.18); }
.status-danger { background: var(--color-danger-soft); color: var(--color-danger); border: 1px solid rgba(251, 113, 133, 0.25); }

.card-image-wrapper {
  width: 100%;
  height: 140px;
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--color-surface-field);
  border: 1px solid var(--color-border-light);
  display: flex;
  align-items: center;
  justify-content: center;
}
.card-image { width: 100%; height: 100%; object-fit: cover; transition: transform var(--duration-base) var(--ease-out-expo); }
.sidebar-card:hover .card-image { transform: scale(1.05); }
.card-image-placeholder { font-size: 40px; opacity: 0.5; }

.object-card-image {
  width: 100%;
  height: 150px;
  object-fit: cover;
  border-radius: var(--radius-sm);
  margin-bottom: 8px;
  border: 1px solid var(--color-border-light);
  background: var(--color-surface-field);
}
.turn-bubble .object-card { min-width: 200px; }
.user-bubble .object-card-badge { background: rgba(255, 255, 255, 0.2); color: #ffffff; }

.composer button,
.secondary-button,
.tab-button {
  min-height: 42px;
  padding: 9px 16px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text-primary);
  cursor: pointer;
  font-size: 14px;
  font-weight: 600;
  line-height: 1.2;
  transition:
    transform var(--duration-fast) var(--ease-out-expo),
    box-shadow var(--duration-fast) var(--ease-out-expo),
    background var(--duration-fast) var(--ease-in-out),
    border-color var(--duration-fast) var(--ease-in-out);
}
.composer button:hover:not(:disabled),
.secondary-button:hover:not(:disabled),
.tab-button:hover:not(:disabled) {
  transform: translateY(-1px);
  box-shadow: var(--shadow-sm);
}
.composer button:active:not(:disabled),
.secondary-button:active:not(:disabled),
.tab-button:active:not(:disabled) { transform: translateY(0); }
.composer button:disabled,
.secondary-button:disabled {
  opacity: 0.55;
  cursor: not-allowed;
  transform: none;
  box-shadow: none;
}

.error-message,
.sidebar-error {
  margin: 0;
  padding: 0 24px 14px;
  color: var(--color-danger);
  font-size: 13px;
  font-weight: 500;
}

.composer {
  flex-shrink: 0;
  display: flex;
  align-items: stretch;
  gap: 12px;
  padding: 20px 24px;
  border-top: 1px solid var(--color-border-light);
  background: var(--color-surface-dim);
}
.composer button {
  min-width: 96px;
  padding-inline: 20px;
  background: linear-gradient(135deg, var(--color-accent), var(--color-accent-strong));
  border-color: transparent;
  color: #f0fdfa;
  box-shadow: 0 14px 28px var(--color-accent-glow);
}
.composer button:hover:not(:disabled) {
  box-shadow: 0 18px 36px var(--color-accent-glow);
  transform: translateY(-2px);
}

.tabs {
  display: flex;
  gap: 8px;
  padding: 16px 24px 12px;
  border-bottom: 1px solid var(--color-border-light);
}
.tab-button { min-width: 80px; }
.tab-button.active {
  background: linear-gradient(135deg, var(--color-accent-strong), var(--color-accent));
  border-color: transparent;
  color: #f0fdfa;
  box-shadow: 0 4px 14px var(--color-accent-glow);
}

.sidebar-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 16px 24px 24px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.sidebar-card {
  padding: 16px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface-raised);
  display: flex;
  flex-direction: column;
  gap: 12px;
  transition: all var(--duration-base) var(--ease-out-expo);
}
.sidebar-card:hover {
  background: var(--color-surface-hover);
  border-color: rgba(245, 158, 11, 0.18);
  transform: translateY(-3px);
  box-shadow: var(--shadow-md), var(--shadow-glow-amber);
}
.card-top { display: flex; gap: 12px; justify-content: space-between; align-items: flex-start; }
.card-title { font-size: 15px; line-height: 1.5; color: var(--color-text-primary); font-weight: 600; }
.card-amount { flex-shrink: 0; color: var(--color-warm-strong); font-weight: 700; }
.card-meta { font-size: 14px; color: var(--color-text-secondary); }

.bot-text-row { display: flex; align-items: flex-start; gap: 8px; }
.bot-text-row p { flex: 1; margin: 0; }
.user-text-row { display: flex; align-items: flex-start; gap: 8px; }
.user-text-row p { flex: 1; margin: 0; }
.user-actions { display: flex; gap: 6px; flex-shrink: 0; align-items: center; }
.copy-button {
  flex-shrink: 0; width: 28px; height: 28px; padding: 0;
  border: 1px solid var(--color-border-light); border-radius: 8px;
  background: var(--color-surface); cursor: pointer;
  font-size: 13px; display: inline-flex; align-items: center; justify-content: center;
  transition: all var(--duration-base) var(--ease-out-expo); color: var(--color-text-muted);
}
.copy-button:hover:not(:disabled) {
  background: var(--color-accent-soft); border-color: var(--color-accent); color: var(--color-accent-strong);
  transform: scale(1.1);
}
.copy-button:disabled { cursor: not-allowed; opacity: 0.65; }
.copy-button.copy-done {
  background: var(--color-success-soft);
  border-color: var(--color-success);
  color: var(--color-success);
}
.copy-button.copy-button-on-accent {
  background: rgba(255, 255, 255, 0.18);
  border-color: rgba(255, 255, 255, 0.32);
  color: #ffffff;
  backdrop-filter: blur(2px);
}
.copy-button.copy-button-on-accent:hover:not(:disabled) {
  background: rgba(255, 255, 255, 0.32);
  border-color: #ffffff;
  color: #ffffff;
}
.copy-button.copy-button-on-accent.copy-done {
  background: rgba(255, 255, 255, 0.92);
  border-color: #ffffff;
  color: var(--color-success);
}

.suggestion-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--color-border-light);
}
.suggestion-chip {
  padding: 6px 14px;
  border: 1px solid rgba(45, 212, 191, 0.14);
  border-radius: var(--radius-full);
  background: var(--color-accent-soft-bg);
  color: var(--color-accent);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: all var(--duration-base) var(--ease-out-expo);
}
.suggestion-chip:hover:not(:disabled) {
  background: var(--color-accent-soft);
  border-color: var(--color-accent);
  transform: translateY(-1px);
}
.suggestion-chip:disabled { opacity: 0.4; cursor: not-allowed; }

.full-width { width: 100%; }
.sidebar .secondary-button.full-width { min-height: 42px; }
.sidebar-empty {
  margin: auto;
  max-width: 420px;
  color: var(--color-text-muted);
  text-align: center;
  line-height: 1.7;
}

@media (max-width: 1180px) {
  .workspace { grid-template-columns: 1fr; }
  .chat-header { flex-direction: column; }
  .sidebar { min-height: auto; height: auto; }
}

@media (max-width: 960px) {
  .chat-aside { width: 320px; }
}

@media (max-width: 720px) {
  .app-shell { padding: 0; }
  .workspace { gap: 0; }
  .chat-card,
  .sidebar {
    min-height: auto;
    height: auto;
    border-radius: 0;
    border-left: none;
    border-right: none;
  }
  .chat-card { min-height: 100vh; }
  .chat-body { flex-direction: column; }
  .chat-aside {
    width: 100%;
    border-right: none;
    border-bottom: 1px solid var(--color-border-light);
    flex-direction: row;
    align-items: stretch;
    overflow-x: auto;
    overflow-y: hidden;
  }
  .chat-aside .controls {
    flex: 1;
    border-bottom: none;
    border-right: 1px solid var(--color-border-light);
    padding: 14px 16px;
  }
  .chat-aside .avatar-stage {
    flex-shrink: 0;
    width: 180px;
    padding: 10px 14px;
  }
  .chat-aside .avatar-stage-header { display: none; }
  .message { max-width: 100%; }
  .composer,
  .field-row { flex-direction: column; align-items: stretch; }
}
</style>