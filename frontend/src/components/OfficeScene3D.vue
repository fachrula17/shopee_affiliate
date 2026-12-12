<script setup>
import { ref, onMounted, onBeforeUnmount, watch, computed } from 'vue'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'

const props = defineProps({
  tasks: {
    type: Array,
    default: () => []
  },
  runStatus: {
    type: String,
    default: 'idle'
  },
  selectedAgent: {
    type: String,
    default: 'manager'
  }
})

const emit = defineEmits(['select-agent'])

const containerRef = ref(null)
const labelPositions = ref({})

const STATION_DEFS = [
  {
    name: 'manager',
    label: 'Manager',
    role: 'Orchestrator',
    pos: [0, 0, -4.4],
    rotY: 0,
    accent: 0x3b82f6
  },
  {
    name: 'research',
    label: 'Research',
    role: 'Product Analyst',
    pos: [-5.2, 0, -2.0],
    rotY: Math.PI / 2,
    accent: 0x06b6d4
  },
  {
    name: 'copywriter',
    label: 'Copywriter',
    role: 'Caption & CTA',
    pos: [-5.2, 0, 1.8],
    rotY: Math.PI / 2,
    accent: 0x8b5cf6
  },
  {
    name: 'design',
    label: 'Design',
    role: 'Visual Studio',
    pos: [-1.8, 0, 3.8],
    rotY: Math.PI,
    accent: 0xec4899
  },
  {
    name: 'video',
    label: 'Video',
    role: 'Storyboard',
    pos: [1.8, 0, 3.8],
    rotY: Math.PI,
    accent: 0xf97316
  },
  {
    name: 'quality',
    label: 'Quality',
    role: 'QA Gate',
    pos: [5.2, 0, 1.8],
    rotY: -Math.PI / 2,
    accent: 0x10b981
  },
  {
    name: 'publishing',
    label: 'Publishing',
    role: 'Queue & Dispatch',
    pos: [5.2, 0, -2.0],
    rotY: -Math.PI / 2,
    accent: 0xeab308
  }
]

const WORKFLOW_ORDER = [
  'research',
  'copywriter',
  'design',
  'video',
  'quality',
  'publishing',
  'manager'
]

const STATUS_COLORS = {
  idle: 0x475569,
  queued: 0x64748b,
  running: 0x38bdf8,
  done: 0x22c55e,
  waiting_approval: 0xf59e0b,
  completed: 0x22c55e,
  failed: 0xef4444,
  rejected: 0xef4444,
  skipped: 0x94a3b8
}

const STATUS_LABELS = {
  idle: 'Standby',
  queued: 'Antre',
  running: 'Bekerja...',
  done: 'Tidur (Selesai)',
  waiting_approval: 'Menunggu Approval',
  completed: 'Tidur (Selesai)',
  failed: 'Gagal',
  rejected: 'Ditolak',
  skipped: 'Dilewati'
}

const stationStatuses = computed(() => {
  const map = {}
  const taskLookup = {}
  for (const t of props.tasks || []) {
    taskLookup[t.agent_name] = t.status
  }

  for (const def of STATION_DEFS) {
    if (def.name === 'manager') {
      map.manager = props.runStatus || 'idle'
    } else {
      map[def.name] = taskLookup[def.name] || 'idle'
    }
  }
  return map
})

let scene = null
let camera = null
let renderer = null
let controls = null
let animFrameId = null
let resizeObserver = null
let packetMesh = null
let packetLight = null

const raycaster = new THREE.Raycaster()
const pointer = new THREE.Vector2()
const stationObjects = {}
const clickableTargets = []

function createWorkstation(def) {
  const group = new THREE.Group()
  group.position.set(...def.pos)
  group.rotation.y = def.rotY
  group.userData.agentName = def.name

  const isManager = def.name === 'manager'
  const deskWidth = isManager ? 2.6 : 2.1
  const deskDepth = isManager ? 1.15 : 1.0

  // Floor pad
  const padGeo = new THREE.CylinderGeometry(isManager ? 1.85 : 1.45, isManager ? 1.9 : 1.5, 0.04, 32)
  const padMat = new THREE.MeshStandardMaterial({
    color: 0x162033,
    roughness: 0.8,
    metalness: 0.2
  })
  const pad = new THREE.Mesh(padGeo, padMat)
  pad.position.y = 0.02
  pad.receiveShadow = true
  pad.userData.agentName = def.name
  group.add(pad)
  clickableTargets.push(pad)

  // Selection ring
  const ringGeo = new THREE.RingGeometry(isManager ? 1.72 : 1.32, isManager ? 1.86 : 1.44, 40)
  const ringMat = new THREE.MeshBasicMaterial({
    color: def.accent,
    side: THREE.DoubleSide,
    transparent: true,
    opacity: 0.15
  })
  const ring = new THREE.Mesh(ringGeo, ringMat)
  ring.rotation.x = -Math.PI / 2
  ring.position.y = 0.05
  group.add(ring)

  // Active working dashed halo ring (spins when running)
  const workHaloGeo = new THREE.TorusGeometry(isManager ? 1.92 : 1.52, 0.03, 8, 24, Math.PI * 1.4)
  const workHaloMat = new THREE.MeshBasicMaterial({
    color: 0x38bdf8,
    transparent: true,
    opacity: 0.0
  })
  const workHalo = new THREE.Mesh(workHaloGeo, workHaloMat)
  workHalo.rotation.x = Math.PI / 2
  workHalo.position.y = 0.07
  group.add(workHalo)

  // Desk top
  const deskGeo = new THREE.BoxGeometry(deskWidth, 0.08, deskDepth)
  const deskMat = new THREE.MeshStandardMaterial({
    color: 0x1e293b,
    roughness: 0.45,
    metalness: 0.3
  })
  const desk = new THREE.Mesh(deskGeo, deskMat)
  desk.position.set(0, 0.78, 0.15)
  desk.castShadow = true
  desk.receiveShadow = true
  desk.userData.agentName = def.name
  group.add(desk)
  clickableTargets.push(desk)

  // Desk front LED status strip
  const ledGeo = new THREE.BoxGeometry(deskWidth - 0.12, 0.04, 0.03)
  const ledMat = new THREE.MeshStandardMaterial({
    color: def.accent,
    emissive: def.accent,
    emissiveIntensity: 0.8
  })
  const ledStrip = new THREE.Mesh(ledGeo, ledMat)
  ledStrip.position.set(0, 0.78, 0.15 + deskDepth / 2 + 0.01)
  group.add(ledStrip)

  // Desk legs
  const legGeo = new THREE.BoxGeometry(0.08, 0.74, 0.08)
  const legMat = new THREE.MeshStandardMaterial({ color: 0x0f172a, metalness: 0.5, roughness: 0.5 })
  const legOffsets = [
    [-deskWidth / 2 + 0.12, 0.37, -deskDepth / 2 + 0.25],
    [deskWidth / 2 - 0.12, 0.37, -deskDepth / 2 + 0.25],
    [-deskWidth / 2 + 0.12, 0.37, deskDepth / 2 + 0.05],
    [deskWidth / 2 - 0.12, 0.37, deskDepth / 2 + 0.05]
  ]
  for (const [lx, ly, lz] of legOffsets) {
    const leg = new THREE.Mesh(legGeo, legMat)
    leg.position.set(lx, ly, lz)
    leg.castShadow = true
    group.add(leg)
  }

  // Monitor stand & screen
  const standGeo = new THREE.BoxGeometry(0.12, 0.24, 0.08)
  const stand = new THREE.Mesh(standGeo, legMat)
  stand.position.set(0, 0.92, 0.35)
  group.add(stand)

  const monitorWidth = isManager ? 1.2 : 0.92
  const monitorGeo = new THREE.BoxGeometry(monitorWidth, 0.56, 0.05)
  const monitorMat = new THREE.MeshStandardMaterial({
    color: 0x0f172a,
    roughness: 0.3,
    metalness: 0.6
  })
  const monitor = new THREE.Mesh(monitorGeo, monitorMat)
  monitor.position.set(0, 1.18, 0.36)
  monitor.castShadow = true
  monitor.userData.agentName = def.name
  group.add(monitor)
  clickableTargets.push(monitor)

  const screenGeo = new THREE.PlaneGeometry(monitorWidth - 0.08, 0.48)
  const screenMat = new THREE.MeshStandardMaterial({
    color: 0x334155,
    emissive: 0x334155,
    emissiveIntensity: 0.55,
    roughness: 0.2
  })
  const screen = new THREE.Mesh(screenGeo, screenMat)
  screen.position.set(0, 1.18, 0.333)
  screen.rotation.y = Math.PI
  group.add(screen)

  // Keyboard
  const kbGeo = new THREE.BoxGeometry(0.54, 0.025, 0.18)
  const kb = new THREE.Mesh(kbGeo, legMat)
  kb.position.set(0, 0.83, -0.02)
  group.add(kb)

  // Chair
  const chairGroup = new THREE.Group()
  chairGroup.position.set(0, 0, -0.58)
  const seat = new THREE.Mesh(
    new THREE.BoxGeometry(0.58, 0.08, 0.54),
    new THREE.MeshStandardMaterial({ color: 0x334155, roughness: 0.7 })
  )
  seat.position.y = 0.46
  seat.castShadow = true
  chairGroup.add(seat)

  const backrest = new THREE.Mesh(
    new THREE.BoxGeometry(0.56, 0.56, 0.08),
    new THREE.MeshStandardMaterial({ color: 0x1e293b, roughness: 0.7 })
  )
  backrest.position.set(0, 0.78, -0.24)
  backrest.castShadow = true
  chairGroup.add(backrest)

  const chairPost = new THREE.Mesh(new THREE.CylinderGeometry(0.05, 0.05, 0.42, 12), legMat)
  chairPost.position.y = 0.23
  chairGroup.add(chairPost)
  group.add(chairGroup)

  // Stylized AI Worker Avatar
  const avatarGroup = new THREE.Group()
  avatarGroup.position.set(0, 0.5, -0.52)

  const bodyMat = new THREE.MeshStandardMaterial({
    color: def.accent,
    roughness: 0.4,
    metalness: 0.2
  })
  const torso = new THREE.Mesh(new THREE.CylinderGeometry(0.18, 0.22, 0.48, 16), bodyMat)
  torso.position.y = 0.28
  torso.castShadow = true
  torso.userData.agentName = def.name
  avatarGroup.add(torso)
  clickableTargets.push(torso)

  const headMat = new THREE.MeshStandardMaterial({
    color: 0xe2e8f0,
    roughness: 0.3,
    metalness: 0.1
  })
  const head = new THREE.Mesh(new THREE.SphereGeometry(0.18, 20, 20), headMat)
  head.position.y = 0.68
  head.castShadow = true
  head.userData.agentName = def.name
  avatarGroup.add(head)
  clickableTargets.push(head)

  const visorMat = new THREE.MeshStandardMaterial({
    color: 0x0f172a,
    emissive: def.accent,
    emissiveIntensity: 0.7
  })
  const visor = new THREE.Mesh(new THREE.BoxGeometry(0.24, 0.08, 0.14), visorMat)
  visor.position.set(0, 0.69, 0.11)
  avatarGroup.add(visor)

  const armGeo = new THREE.CylinderGeometry(0.045, 0.045, 0.34, 10)
  const leftArm = new THREE.Mesh(armGeo, bodyMat)
  leftArm.position.set(-0.22, 0.34, 0.16)
  leftArm.rotation.x = -Math.PI / 3
  avatarGroup.add(leftArm)

  const rightArm = new THREE.Mesh(armGeo, bodyMat)
  rightArm.position.set(0.22, 0.34, 0.16)
  rightArm.rotation.x = -Math.PI / 3
  avatarGroup.add(rightArm)

  group.add(avatarGroup)

  // Floating status beacon orb above workstation
  const beaconMat = new THREE.MeshStandardMaterial({
    color: STATUS_COLORS.idle,
    emissive: STATUS_COLORS.idle,
    emissiveIntensity: 0.9
  })
  const beacon = new THREE.Mesh(new THREE.OctahedronGeometry(0.14, 0), beaconMat)
  beacon.position.set(0, 1.88, 0.15)
  group.add(beacon)

  // Sleeping "Zzz" floating bubbles (visible when done/completed)
  const zzzGroup = new THREE.Group()
  zzzGroup.position.set(0.18, 1.38, -0.32)
  zzzGroup.visible = false
  const zzzMat = new THREE.MeshStandardMaterial({
    color: 0x93c5fd,
    emissive: 0x60a5fa,
    emissiveIntensity: 1.1
  })
  const zzzBubbles = []
  for (let i = 0; i < 3; i++) {
    const bubble = new THREE.Mesh(
      new THREE.SphereGeometry(0.045 + i * 0.018, 10, 10),
      zzzMat
    )
    bubble.position.set(i * 0.12, i * 0.18, 0)
    zzzGroup.add(bubble)
    zzzBubbles.push(bubble)
  }
  group.add(zzzGroup)

  scene.add(group)

  stationObjects[def.name] = {
    def,
    group,
    ringMat,
    workHalo,
    workHaloMat,
    ledMat,
    screenMat,
    visorMat,
    beacon,
    beaconMat,
    zzzGroup,
    zzzBubbles,
    avatarGroup,
    head,
    leftArm,
    rightArm,
    anchorLocal: new THREE.Vector3(0, 2.25, 0)
  }
}

function createOfficeEnvironment() {
  // Floor
  const floorGeo = new THREE.PlaneGeometry(24, 20)
  const floorMat = new THREE.MeshStandardMaterial({
    color: 0x0f172a,
    roughness: 0.85,
    metalness: 0.15
  })
  const floor = new THREE.Mesh(floorGeo, floorMat)
  floor.rotation.x = -Math.PI / 2
  floor.receiveShadow = true
  scene.add(floor)

  const grid = new THREE.GridHelper(22, 22, 0x1e293b, 0x162033)
  grid.position.y = 0.01
  scene.add(grid)

  // Central rug / workflow core
  const coreRug = new THREE.Mesh(
    new THREE.RingGeometry(1.6, 4.5, 48),
    new THREE.MeshStandardMaterial({
      color: 0x162238,
      roughness: 0.9,
      side: THREE.DoubleSide
    })
  )
  coreRug.rotation.x = -Math.PI / 2
  coreRug.position.y = 0.015
  scene.add(coreRug)

  // Back accent wall
  const wallMat = new THREE.MeshStandardMaterial({
    color: 0x111827,
    roughness: 0.7,
    metalness: 0.2
  })
  const backWall = new THREE.Mesh(new THREE.BoxGeometry(18, 4.2, 0.25), wallMat)
  backWall.position.set(0, 2.1, -6.5)
  backWall.receiveShadow = true
  scene.add(backWall)

  // Neon architectural bar on back wall
  const neonBar = new THREE.Mesh(
    new THREE.BoxGeometry(9.5, 0.08, 0.08),
    new THREE.MeshStandardMaterial({
      color: 0x3b82f6,
      emissive: 0x3b82f6,
      emissiveIntensity: 1.4
    })
  )
  neonBar.position.set(0, 3.2, -6.34)
  scene.add(neonBar)

  // Decorative plants in corners
  const potMat = new THREE.MeshStandardMaterial({ color: 0x334155, roughness: 0.7 })
  const leafMat = new THREE.MeshStandardMaterial({ color: 0x15803d, roughness: 0.6 })
  const plantSpots = [
    [-7.6, -5.4],
    [7.6, -5.4],
    [-7.6, 5.2],
    [7.6, 5.2]
  ]
  for (const [px, pz] of plantSpots) {
    const pot = new THREE.Mesh(new THREE.CylinderGeometry(0.32, 0.24, 0.5, 12), potMat)
    pot.position.set(px, 0.25, pz)
    pot.castShadow = true
    scene.add(pot)

    const foliage = new THREE.Mesh(new THREE.DodecahedronGeometry(0.45, 0), leafMat)
    foliage.position.set(px, 0.78, pz)
    foliage.castShadow = true
    scene.add(foliage)
  }

  // Workflow connector lines on floor
  const linePoints = WORKFLOW_ORDER.map(name => {
    const def = STATION_DEFS.find(d => d.name === name)
    return new THREE.Vector3(def.pos[0], 0.04, def.pos[2])
  })
  const lineGeo = new THREE.BufferGeometry().setFromPoints(linePoints)
  const lineMat = new THREE.LineBasicMaterial({
    color: 0x3b82f6,
    transparent: true,
    opacity: 0.45
  })
  const pathLine = new THREE.Line(lineGeo, lineMat)
  scene.add(pathLine)

  // Moving data packet orb
  packetMesh = new THREE.Mesh(
    new THREE.SphereGeometry(0.16, 16, 16),
    new THREE.MeshStandardMaterial({
      color: 0x38bdf8,
      emissive: 0x38bdf8,
      emissiveIntensity: 1.8
    })
  )
  packetMesh.visible = false
  scene.add(packetMesh)

  packetLight = new THREE.PointLight(0x38bdf8, 1.5, 4)
  packetMesh.add(packetLight)
}

function initScene() {
  const container = containerRef.value
  if (!container) return

  const width = container.clientWidth || 800
  const height = container.clientHeight || 520

  scene = new THREE.Scene()
  scene.background = new THREE.Color(0x0b1120)
  scene.fog = new THREE.Fog(0x0b1120, 16, 32)

  camera = new THREE.PerspectiveCamera(46, width / height, 0.1, 100)
  camera.position.set(0, 9.2, 11.4)

  renderer = new THREE.WebGLRenderer({ antialias: true })
  renderer.setSize(width, height)
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
  renderer.shadowMap.enabled = true
  renderer.shadowMap.type = THREE.PCFSoftShadowMap
  container.appendChild(renderer.domElement)

  controls = new OrbitControls(camera, renderer.domElement)
  controls.enableDamping = true
  controls.dampingFactor = 0.07
  controls.maxPolarAngle = Math.PI / 2.12
  controls.minDistance = 5
  controls.maxDistance = 22
  controls.target.set(0, 0.7, 0)

  // Lights
  const hemi = new THREE.HemisphereLight(0xcbd5e1, 0x0f172a, 0.85)
  scene.add(hemi)

  const dirLight = new THREE.DirectionalLight(0xffffff, 1.35)
  dirLight.position.set(7, 13, 8)
  dirLight.castShadow = true
  dirLight.shadow.mapSize.width = 1024
  dirLight.shadow.mapSize.height = 1024
  dirLight.shadow.camera.near = 2
  dirLight.shadow.camera.far = 30
  dirLight.shadow.camera.left = -10
  dirLight.shadow.camera.right = 10
  dirLight.shadow.camera.top = 10
  dirLight.shadow.camera.bottom = -10
  scene.add(dirLight)

  const blueAccent = new THREE.PointLight(0x3b82f6, 1.8, 16)
  blueAccent.position.set(0, 4.2, -4.5)
  scene.add(blueAccent)

  createOfficeEnvironment()
  for (const def of STATION_DEFS) {
    createWorkstation(def)
  }

  renderer.domElement.addEventListener('pointerdown', handlePointerDown)
  renderer.domElement.addEventListener('pointermove', handlePointerMove)

  resizeObserver = new ResizeObserver(handleResize)
  resizeObserver.observe(container)

  animate()
}

function handleResize() {
  const container = containerRef.value
  if (!container || !renderer || !camera) return
  const width = container.clientWidth
  const height = container.clientHeight
  if (!width || !height) return
  camera.aspect = width / height
  camera.updateProjectionMatrix()
  renderer.setSize(width, height)
}

function getHitAgent(event) {
  if (!renderer || !camera) return null
  const rect = renderer.domElement.getBoundingClientRect()
  pointer.x = ((event.clientX - rect.left) / rect.width) * 2 - 1
  pointer.y = -((event.clientY - rect.top) / rect.height) * 2 + 1
  raycaster.setFromCamera(pointer, camera)
  const hits = raycaster.intersectObjects(clickableTargets, false)
  if (!hits.length) return null
  return hits[0].object.userData?.agentName || null
}

function handlePointerDown(event) {
  const hitAgent = getHitAgent(event)
  if (hitAgent) {
    emit('select-agent', hitAgent)
  }
}

function handlePointerMove(event) {
  if (!renderer) return
  const hitAgent = getHitAgent(event)
  renderer.domElement.style.cursor = hitAgent ? 'pointer' : 'grab'
}

function resetCamera() {
  if (!camera || !controls) return
  camera.position.set(0, 9.2, 11.4)
  controls.target.set(0, 0.7, 0)
  controls.update()
}

defineExpose({ resetCamera })

const clock = new THREE.Clock()

function updateLabelProjections() {
  const container = containerRef.value
  if (!container || !camera) return
  const width = container.clientWidth
  const height = container.clientHeight
  const projected = {}
  const worldVec = new THREE.Vector3()

  for (const def of STATION_DEFS) {
    const st = stationObjects[def.name]
    if (!st) continue
    worldVec.copy(st.anchorLocal)
    st.group.localToWorld(worldVec)
    worldVec.project(camera)

    if (worldVec.z > 1) continue
    const x = (worldVec.x * 0.5 + 0.5) * width
    const y = (-worldVec.y * 0.5 + 0.5) * height
    projected[def.name] = {
      x,
      y,
      status: stationStatuses.value[def.name] || 'idle',
      label: def.label
    }
  }
  labelPositions.value = projected
}

function animate() {
  animFrameId = requestAnimationFrame(animate)
  const elapsed = clock.getElapsedTime()
  const statuses = stationStatuses.value

  let activeAgentName = null

  // Cari worker (non-manager) yang sedang running terlebih dahulu
  for (const def of STATION_DEFS) {
    if (def.name !== 'manager' && (statuses[def.name] || 'idle') === 'running') {
      activeAgentName = def.name
      break
    }
  }

  for (const def of STATION_DEFS) {
    const st = stationObjects[def.name]
    if (!st) continue

    const status = statuses[def.name] || 'idle'
    const isSelected = props.selectedAgent === def.name
    const statusColor = STATUS_COLORS[status] ?? STATUS_COLORS.idle

    st.beaconMat.color.setHex(statusColor)
    st.beaconMat.emissive.setHex(statusColor)
    st.screenMat.color.setHex(statusColor)
    st.screenMat.emissive.setHex(statusColor)

    st.ringMat.opacity = isSelected ? 0.85 : status === 'running' ? 0.55 : 0.16
    st.beacon.rotation.y = elapsed * 1.4
    st.zzzGroup.visible = false
    st.workHaloMat.opacity = 0

    if (status === 'running') {
      const pulse = 0.65 + 0.45 * Math.sin(elapsed * 6.0)
      st.ledMat.emissiveIntensity = 1.6
      st.screenMat.emissiveIntensity = pulse
      st.visorMat.emissiveIntensity = 1.5
      st.beacon.position.y = 1.92 + Math.sin(elapsed * 5.0) * 0.1
      st.workHaloMat.opacity = 0.85
      st.workHalo.rotation.z = elapsed * 2.4

      if (def.name === 'manager' && activeAgentName && stationObjects[activeAgentName]) {
        const targetPos = stationObjects[activeAgentName].def.pos
        const dx = targetPos[0] - def.pos[0]
        const dz = targetPos[2] - def.pos[2]
        const lookAngle = Math.atan2(dx, dz)
        st.avatarGroup.rotation.y = lookAngle * 0.45
        st.head.rotation.y = lookAngle * 0.45 + Math.sin(elapsed * 2.5) * 0.12
      } else {
        st.avatarGroup.rotation.y = Math.sin(elapsed * 2.0) * 0.14
        st.head.rotation.y = Math.sin(elapsed * 3.0) * 0.26
      }

      st.avatarGroup.rotation.x = 0.14 + Math.sin(elapsed * 4.0) * 0.05
      st.avatarGroup.position.set(
        Math.sin(elapsed * 2.6) * 0.045,
        0.5 + Math.abs(Math.sin(elapsed * 4.5)) * 0.055,
        -0.46
      )
      st.leftArm.rotation.x = -Math.PI / 2.5 + Math.sin(elapsed * 18.0) * 0.32
      st.rightArm.rotation.x = -Math.PI / 2.5 - Math.sin(elapsed * 18.0) * 0.32
      st.head.rotation.x = -0.05 + Math.sin(elapsed * 3.2) * 0.06
    } else if (status === 'done' || status === 'completed') {
      // Sleeping animation: slump forward resting on desk with gentle breathing + Zzz bubbles
      const breath = Math.sin(elapsed * 1.6 + def.pos[0])
      st.ledMat.emissiveIntensity = 0.35
      st.screenMat.emissiveIntensity = 0.18
      st.visorMat.emissiveIntensity = 0.05
      st.beacon.position.y = 1.85
      st.avatarGroup.position.set(0, 0.45 + breath * 0.015, -0.34)
      st.avatarGroup.rotation.x = 0.65 + breath * 0.03
      st.avatarGroup.rotation.y = 0.08
      st.leftArm.rotation.x = -Math.PI / 2.0
      st.rightArm.rotation.x = -Math.PI / 2.0
      st.head.rotation.x = 0.48 + breath * 0.04
      st.head.rotation.y = 0.18
      st.zzzGroup.visible = true
      st.zzzBubbles.forEach((b, idx) => {
        const phase = (elapsed * 0.9 + idx * 0.33) % 1
        b.position.y = phase * 0.6
        b.position.x = idx * 0.1 + Math.sin(elapsed * 2 + idx) * 0.04
        b.scale.setScalar(0.75 + phase * 0.55)
      })
    } else if (status === 'waiting_approval') {
      st.ledMat.emissiveIntensity = 1.1 + 0.4 * Math.sin(elapsed * 4.0)
      st.screenMat.emissiveIntensity = 0.8
      st.visorMat.emissiveIntensity = 1.0
      st.beacon.position.y = 1.95 + Math.sin(elapsed * 3.0) * 0.1
      st.avatarGroup.position.set(0, 0.52, -0.52)
      st.avatarGroup.rotation.x = 0
      st.avatarGroup.rotation.y = Math.sin(elapsed * 1.4) * 0.2
      st.leftArm.rotation.x = -Math.PI / 3
      st.rightArm.rotation.x = -Math.PI / 3
      st.head.rotation.x = 0
      st.head.rotation.y = Math.sin(elapsed * 1.8) * 0.28
    } else if (status === 'failed' || status === 'rejected') {
      st.ledMat.emissiveIntensity = 1.2
      st.screenMat.emissiveIntensity = 0.9
      st.beacon.position.y = 1.82
      st.avatarGroup.position.set(0, 0.47, -0.52)
      st.avatarGroup.rotation.x = 0.15
      st.avatarGroup.rotation.y = 0
      st.head.rotation.x = 0.25
    } else {
      // Idle / queued subtle breathing & looking around
      st.ledMat.emissiveIntensity = 0.35
      st.screenMat.emissiveIntensity = 0.25
      st.visorMat.emissiveIntensity = 0.45
      st.beacon.position.y = 1.85 + Math.sin(elapsed * 1.2 + def.pos[0]) * 0.03
      st.leftArm.rotation.x = -Math.PI / 3.4
      st.rightArm.rotation.x = -Math.PI / 3.4
      st.avatarGroup.position.set(0, 0.5 + Math.sin(elapsed * 1.5 + def.pos[2]) * 0.015, -0.52)
      st.avatarGroup.rotation.x = 0
      st.avatarGroup.rotation.y = Math.sin(elapsed * 0.6 + def.pos[0]) * 0.08
      st.head.rotation.x = 0
      st.head.rotation.y = Math.sin(elapsed * 0.8 + def.pos[0]) * 0.14
    }
  }

  // Packet transfer animation between previous agent and active agent
  if (packetMesh) {
    if (activeAgentName && activeAgentName !== 'manager') {
      const idx = WORKFLOW_ORDER.indexOf(activeAgentName)
      const prevName = idx > 0 ? WORKFLOW_ORDER[idx - 1] : 'manager'
      const fromDef = STATION_DEFS.find(d => d.name === prevName)
      const toDef = STATION_DEFS.find(d => d.name === activeAgentName)
      if (fromDef && toDef) {
        packetMesh.visible = true
        const t = (elapsed * 0.75) % 1
        packetMesh.position.set(
          THREE.MathUtils.lerp(fromDef.pos[0], toDef.pos[0], t),
          0.35 + Math.sin(t * Math.PI) * 0.65,
          THREE.MathUtils.lerp(fromDef.pos[2], toDef.pos[2], t)
        )
      }
    } else if (props.runStatus === 'waiting_approval') {
      const pubDef = STATION_DEFS.find(d => d.name === 'publishing')
      const mgrDef = STATION_DEFS.find(d => d.name === 'manager')
      if (pubDef && mgrDef) {
        packetMesh.visible = true
        const t = (elapsed * 0.55) % 1
        packetMesh.position.set(
          THREE.MathUtils.lerp(pubDef.pos[0], mgrDef.pos[0], t),
          0.35 + Math.sin(t * Math.PI) * 0.7,
          THREE.MathUtils.lerp(pubDef.pos[2], mgrDef.pos[2], t)
        )
      }
    } else {
      packetMesh.visible = false
    }
  }

  controls?.update()
  renderer?.render(scene, camera)
  updateLabelProjections()
}

watch(
  () => [props.tasks, props.runStatus, props.selectedAgent],
  () => {
    updateLabelProjections()
  },
  { deep: true }
)

onMounted(() => {
  initScene()
})

onBeforeUnmount(() => {
  if (animFrameId) cancelAnimationFrame(animFrameId)
  if (resizeObserver) resizeObserver.disconnect()
  if (renderer?.domElement) {
    renderer.domElement.removeEventListener('pointerdown', handlePointerDown)
    renderer.domElement.removeEventListener('pointermove', handlePointerMove)
  }
  controls?.dispose()
  renderer?.dispose()
})
</script>

<template>
  <div class="office-canvas-wrapper">
    <div ref="containerRef" class="office-canvas"></div>

    <div class="label-layer">
      <button
        v-for="(info, agentName) in labelPositions"
        :key="agentName"
        type="button"
        class="agent-badge"
        :class="[
          `status-${info.status}`,
          { selected: selectedAgent === agentName }
        ]"
        :style="{
          left: `${info.x}px`,
          top: `${info.y}px`
        }"
        @click="emit('select-agent', agentName)"
      >
        <span class="badge-dot"></span>
        <span class="badge-name">{{ info.label }}</span>
        <span class="badge-status">
          {{ info.status === 'done' || info.status === 'completed' ? '💤 Tidur (Selesai)' : (STATUS_LABELS[info.status] || info.status) }}
        </span>
      </button>
    </div>

    <div class="viewport-controls">
      <span class="viewport-hint">Drag: putar · Scroll: zoom · Klik meja: inspeksi output</span>
      <button type="button" class="cam-reset-btn" @click="resetCamera">
        Reset Kamera
      </button>
    </div>
  </div>
</template>

<style scoped>
.office-canvas-wrapper {
  position: relative;
  width: 100%;
  height: 540px;
  border-radius: 14px;
  overflow: hidden;
  border: 1px solid #334155;
  background: #0b1120;
}

.office-canvas {
  width: 100%;
  height: 100%;
}

.label-layer {
  position: absolute;
  inset: 0;
  pointer-events: none;
  overflow: hidden;
}

.agent-badge {
  position: absolute;
  transform: translate(-50%, -100%);
  pointer-events: auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 999px;
  border: 1px solid #475569;
  background: rgba(15, 23, 42, 0.88);
  color: #f8fafc;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  backdrop-filter: blur(4px);
  transition: border-color 0.2s, transform 0.15s;
}

.agent-badge:hover,
.agent-badge.selected {
  border-color: #38bdf8;
  transform: translate(-50%, -105%) scale(1.04);
}

.badge-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #64748b;
}

.badge-status {
  color: #94a3b8;
  font-weight: 500;
}

.agent-badge.status-running {
  border-color: #38bdf8;
}
.agent-badge.status-running .badge-dot {
  background: #38bdf8;
  box-shadow: 0 0 8px #38bdf8;
}
.agent-badge.status-running .badge-status {
  color: #7dd3fc;
}

.agent-badge.status-done .badge-dot,
.agent-badge.status-completed .badge-dot {
  background: #22c55e;
}
.agent-badge.status-done .badge-status,
.agent-badge.status-completed .badge-status {
  color: #86efac;
}

.agent-badge.status-waiting_approval .badge-dot {
  background: #f59e0b;
}
.agent-badge.status-waiting_approval .badge-status {
  color: #fcd34d;
}

.agent-badge.status-failed .badge-dot,
.agent-badge.status-rejected .badge-dot {
  background: #ef4444;
}
.agent-badge.status-failed .badge-status,
.agent-badge.status-rejected .badge-status {
  color: #fca5a5;
}

.viewport-controls {
  position: absolute;
  left: 14px;
  right: 14px;
  bottom: 12px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  pointer-events: none;
}

.viewport-hint {
  padding: 6px 10px;
  border-radius: 8px;
  background: rgba(15, 23, 42, 0.82);
  color: #94a3b8;
  font-size: 11px;
}

.cam-reset-btn {
  pointer-events: auto;
  padding: 7px 12px;
  border: 1px solid #475569;
  border-radius: 8px;
  background: rgba(30, 41, 59, 0.9);
  color: #e2e8f0;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.cam-reset-btn:hover {
  background: #334155;
}

@media (max-width: 720px) {
  .office-canvas-wrapper {
    height: 400px;
  }

  .viewport-hint {
    display: none;
  }
}
</style>
