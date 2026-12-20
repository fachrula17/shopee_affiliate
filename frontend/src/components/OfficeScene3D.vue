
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
  },
  socialAdminStatus: {
    type: Object,
    default: () => ({})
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
    pos: [0, 0, -5.1],
    rotY: 0,
    accent: 0x3b82f6
  },
  {
    name: 'research',
    label: 'Research',
    role: 'Product Analyst',
    pos: [-5.4, 0, -1.8],
    rotY: 0,
    accent: 0x06b6d4
  },
  {
    name: 'content_analyze',
    label: 'Content Analyze',
    role: 'Content Strategist',
    pos: [-1.8, 0, -1.8],
    rotY: 0,
    accent: 0xa78bfa
  },
  {
    name: 'copywriter',
    label: 'Copywriter',
    role: 'Caption & CTA',
    pos: [1.8, 0, -1.8],
    rotY: 0,
    accent: 0x8b5cf6
  },
  {
    name: 'design',
    label: 'Design',
    role: 'Visual Studio',
    pos: [5.4, 0, -1.8],
    rotY: 0,
    accent: 0xec4899
  },
  {
    name: 'video',
    label: 'Video',
    role: 'Storyboard',
    pos: [-5.4, 0, 2.6],
    rotY: Math.PI,
    accent: 0xf97316
  },
  {
    name: 'quality',
    label: 'Quality',
    role: 'QA Gate',
    pos: [-1.8, 0, 2.6],
    rotY: Math.PI,
    accent: 0x10b981
  },
  {
    name: 'publishing',
    label: 'Publishing',
    role: 'Queue & Dispatch',
    pos: [1.8, 0, 2.6],
    rotY: Math.PI,
    accent: 0xeab308
  },
  {
    name: 'social_admin',
    label: 'Admin Sosmed',
    role: 'Threads Community',
    pos: [5.4, 0, 2.6],
    rotY: Math.PI,
    accent: 0xf43f5e
  }
]

const WORKFLOW_ORDER = [
  'research',
  'content_analyze',
  'copywriter',
  'design',
  'video',
  'quality',
  'publishing',
  'social_admin'
]

const STATUS_COLORS = {
  idle: 0x475569,
  queued: 0x64748b,
  running: 0x38bdf8,
  active_shift: 0xf43f5e,
  dancing: 0xa855f7,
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
  active_shift: 'Aktif (Threads)',
  dancing: '💃 Off-Shift (Joget)',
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

  for (const task of props.tasks || []) {
    taskLookup[task.agent_name] = task.status
  }

  for (const def of STATION_DEFS) {
    if (def.name === 'manager') {
      map[def.name] = props.runStatus || 'idle'
    } else if (def.name === 'social_admin') {
      const sa = props.socialAdminStatus || {}
      map[def.name] = sa.is_running
        ? 'running'
        : (sa.shift?.office_status || 'dancing')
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

let managerPatrol = null
let managerPatrolPath = null
let managerLeftArm = null
let managerRightArm = null
let managerLeftLeg = null
let managerRightLeg = null

const raycaster = new THREE.Raycaster()
const pointer = new THREE.Vector2()
const stationObjects = {}
const clickableTargets = []

const clock = new THREE.Clock()

function createMaterial(color, options = {}) {
  return new THREE.MeshStandardMaterial({
    color,
    roughness: 0.55,
    metalness: 0.2,
    ...options
  })
}

function addClickable(mesh, agentName) {
  mesh.userData.agentName = agentName
  clickableTargets.push(mesh)
}

function createWorkstation(def) {
  const group = new THREE.Group()
  group.position.set(...def.pos)
  group.rotation.y = def.rotY
  group.userData.agentName = def.name

  const isManager = def.name === 'manager'
  const deskWidth = isManager ? 2.45 : 2.15
  const deskDepth = isManager ? 1.12 : 1.0

  // Alas workstation berbentuk persegi panjang.
  const pad = new THREE.Mesh(
    new THREE.BoxGeometry(
      isManager ? 3.0 : 2.75,
      0.045,
      isManager ? 2.15 : 1.95
    ),
    createMaterial(0x162033, { roughness: 0.85 })
  )

  pad.position.y = 0.025
  pad.receiveShadow = true
  addClickable(pad, def.name)
  group.add(pad)

  // Bingkai seleksi persegi panjang.
  const ring = new THREE.Mesh(
    new THREE.BoxGeometry(
      isManager ? 3.02 : 2.77,
      0.025,
      isManager ? 2.17 : 1.97
    ),
    new THREE.MeshBasicMaterial({
      color: def.accent,
      transparent: true,
      opacity: 0.16,
      wireframe: true
    })
  )

  ring.position.y = 0.065
  group.add(ring)

  // Meja utama.
  const desk = new THREE.Mesh(
    new THREE.BoxGeometry(deskWidth, 0.09, deskDepth),
    createMaterial(0x263449, {
      roughness: 0.4,
      metalness: 0.35
    })
  )

  desk.position.set(0, 0.78, 0.12)
  desk.castShadow = true
  desk.receiveShadow = true
  addClickable(desk, def.name)
  group.add(desk)

  // LED status di sisi depan meja.
  const ledMat = new THREE.MeshStandardMaterial({
    color: def.accent,
    emissive: def.accent,
    emissiveIntensity: 0.65
  })

  const ledStrip = new THREE.Mesh(
    new THREE.BoxGeometry(deskWidth - 0.12, 0.035, 0.025),
    ledMat
  )

  ledStrip.position.set(0, 0.78, 0.12 + deskDepth / 2 + 0.012)
  group.add(ledStrip)

  // Kaki meja.
  const legMat = createMaterial(0x0f172a, {
    metalness: 0.55,
    roughness: 0.45
  })

  const legGeo = new THREE.BoxGeometry(0.075, 0.74, 0.075)

  const legOffsets = [
    [-deskWidth / 2 + 0.12, 0.37, -deskDepth / 2 + 0.12],
    [deskWidth / 2 - 0.12, 0.37, -deskDepth / 2 + 0.12],
    [-deskWidth / 2 + 0.12, 0.37, deskDepth / 2 - 0.12],
    [deskWidth / 2 - 0.12, 0.37, deskDepth / 2 - 0.12]
  ]

  for (const [x, y, z] of legOffsets) {
    const leg = new THREE.Mesh(legGeo, legMat)
    leg.position.set(x, y, z)
    leg.castShadow = true
    group.add(leg)
  }

  // Monitor.
  const stand = new THREE.Mesh(
    new THREE.BoxGeometry(0.12, 0.22, 0.08),
    legMat
  )

  stand.position.set(0, 0.92, 0.34)
  group.add(stand)

  const monitorWidth = isManager ? 1.15 : 0.95

  const monitor = new THREE.Mesh(
    new THREE.BoxGeometry(monitorWidth, 0.55, 0.055),
    createMaterial(0x0b1220, {
      roughness: 0.3,
      metalness: 0.55
    })
  )

  monitor.position.set(0, 1.18, 0.35)
  monitor.castShadow = true
  addClickable(monitor, def.name)
  group.add(monitor)

  const screenMat = new THREE.MeshStandardMaterial({
    color: 0x334155,
    emissive: 0x334155,
    emissiveIntensity: 0.4,
    roughness: 0.2
  })

  const screen = new THREE.Mesh(
    new THREE.PlaneGeometry(monitorWidth - 0.08, 0.47),
    screenMat
  )

  screen.position.set(0, 1.18, 0.319)
  screen.rotation.y = Math.PI
  group.add(screen)

  // Keyboard.
  const keyboard = new THREE.Mesh(
    new THREE.BoxGeometry(0.55, 0.025, 0.18),
    createMaterial(0x64748b)
  )

  keyboard.position.set(0, 0.84, -0.02)
  group.add(keyboard)

  // Kursi.
  const chairGroup = new THREE.Group()
  chairGroup.position.set(0, 0, -0.58)

  const chairMat = createMaterial(0x334155)

  const seat = new THREE.Mesh(
    new THREE.BoxGeometry(0.58, 0.08, 0.52),
    chairMat
  )

  seat.position.y = 0.46
  seat.castShadow = true
  chairGroup.add(seat)

  const backrest = new THREE.Mesh(
    new THREE.BoxGeometry(0.56, 0.55, 0.08),
    createMaterial(0x1e293b)
  )

  backrest.position.set(0, 0.77, -0.23)
  chairGroup.add(backrest)

  const chairPost = new THREE.Mesh(
    new THREE.CylinderGeometry(0.045, 0.045, 0.42, 12),
    legMat
  )

  chairPost.position.y = 0.23
  chairGroup.add(chairPost)
  group.add(chairGroup)

  // Avatar worker.
  const avatarGroup = new THREE.Group()
  avatarGroup.position.set(0, 0.5, -0.5)

  const bodyMat = createMaterial(def.accent, {
    roughness: 0.4,
    metalness: 0.2
  })

  const torso = new THREE.Mesh(
    new THREE.CylinderGeometry(0.18, 0.22, 0.48, 16),
    bodyMat
  )

  torso.position.y = 0.28
  torso.castShadow = true
  addClickable(torso, def.name)
  avatarGroup.add(torso)

  const head = new THREE.Mesh(
    new THREE.SphereGeometry(0.18, 20, 20),
    createMaterial(0xe2e8f0, { roughness: 0.3 })
  )

  head.position.y = 0.68
  head.castShadow = true
  addClickable(head, def.name)
  avatarGroup.add(head)

  const visorMat = new THREE.MeshStandardMaterial({
    color: 0x0f172a,
    emissive: def.accent,
    emissiveIntensity: 0.65
  })

  const visor = new THREE.Mesh(
    new THREE.BoxGeometry(0.24, 0.08, 0.14),
    visorMat
  )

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

  // Beacon status.
  const beaconMat = new THREE.MeshStandardMaterial({
    color: STATUS_COLORS.idle,
    emissive: STATUS_COLORS.idle,
    emissiveIntensity: 0.9
  })

  const beacon = new THREE.Mesh(
    new THREE.OctahedronGeometry(0.13, 0),
    beaconMat
  )

  beacon.position.set(0, 1.88, 0.12)
  group.add(beacon)

  // Animasi tidur.
  const zzzGroup = new THREE.Group()
  zzzGroup.position.set(0.18, 1.38, -0.32)
  zzzGroup.visible = false

  const zzzMat = new THREE.MeshStandardMaterial({
    color: 0x93c5fd,
    emissive: 0x60a5fa,
    emissiveIntensity: 1.0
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
    ring,
    ringMat: ring.material,
    workHalo: null,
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

function createManagerPatrol() {
  managerPatrol = new THREE.Group()

  const bodyMat = createMaterial(0x2563eb, {
    roughness: 0.4,
    metalness: 0.25
  })

  const darkMat = createMaterial(0x172554)
  const skinMat = createMaterial(0xe2e8f0)

  const torso = new THREE.Mesh(
    new THREE.CapsuleGeometry(0.19, 0.38, 4, 8),
    bodyMat
  )

  torso.position.y = 0.9
  torso.castShadow = true
  managerPatrol.add(torso)

  const head = new THREE.Mesh(
    new THREE.SphereGeometry(0.17, 18, 18),
    skinMat
  )

  head.position.y = 1.32
  managerPatrol.add(head)

  const badge = new THREE.Mesh(
    new THREE.BoxGeometry(0.12, 0.08, 0.025),
    createMaterial(0xfbbf24, {
      emissive: 0xf59e0b,
      emissiveIntensity: 0.4
    })
  )

  badge.position.set(0, 0.98, 0.19)
  managerPatrol.add(badge)

  const armGeo = new THREE.CapsuleGeometry(0.055, 0.25, 3, 6)

  managerLeftArm = new THREE.Group()
  managerLeftArm.position.set(-0.24, 1.05, 0)

  const leftArmMesh = new THREE.Mesh(armGeo, bodyMat)
  leftArmMesh.position.y = -0.16
  managerLeftArm.add(leftArmMesh)
  managerPatrol.add(managerLeftArm)

  managerRightArm = new THREE.Group()
  managerRightArm.position.set(0.24, 1.05, 0)

  const rightArmMesh = new THREE.Mesh(armGeo, bodyMat)
  rightArmMesh.position.y = -0.16
  managerRightArm.add(rightArmMesh)
  managerPatrol.add(managerRightArm)

  const legGeo = new THREE.CapsuleGeometry(0.065, 0.27, 3, 6)

  managerLeftLeg = new THREE.Group()
  managerLeftLeg.position.set(-0.11, 0.62, 0)

  const leftLegMesh = new THREE.Mesh(legGeo, darkMat)
  leftLegMesh.position.y = -0.16
  managerLeftLeg.add(leftLegMesh)
  managerPatrol.add(managerLeftLeg)

  managerRightLeg = new THREE.Group()
  managerRightLeg.position.set(0.11, 0.62, 0)

  const rightLegMesh = new THREE.Mesh(legGeo, darkMat)
  rightLegMesh.position.y = -0.16
  managerRightLeg.add(rightLegMesh)
  managerPatrol.add(managerRightLeg)

  // Jalur patroli mengitari lorong tengah, tidak melewati meja.
  const patrolPoints = [
    new THREE.Vector3(-7.2, 0, -0.1),
    new THREE.Vector3(-7.2, 0, 1.0),
    new THREE.Vector3(-5.8, 0, 4.55),
    new THREE.Vector3(-2.0, 0, 4.65),
    new THREE.Vector3(2.0, 0, 4.65),
    new THREE.Vector3(5.8, 0, 4.55),
    new THREE.Vector3(7.2, 0, 1.0),
    new THREE.Vector3(7.2, 0, -0.1),
    new THREE.Vector3(5.8, 0, -3.8),
    new THREE.Vector3(2.0, 0, -3.95),
    new THREE.Vector3(-2.0, 0, -3.95),
    new THREE.Vector3(-5.8, 0, -3.8)
  ]

  managerPatrolPath = new THREE.CatmullRomCurve3(
    patrolPoints,
    true,
    'catmullrom',
    0.35
  )

  managerPatrol.position.y = 0
  scene.add(managerPatrol)
}

function createOfficeEnvironment() {
  const floor = new THREE.Mesh(
    new THREE.PlaneGeometry(26, 22),
    createMaterial(0x0f172a, {
      roughness: 0.85,
      metalness: 0.15
    })
  )

  floor.rotation.x = -Math.PI / 2
  floor.receiveShadow = true
  scene.add(floor)

  const grid = new THREE.GridHelper(24, 24, 0x1e293b, 0x162033)
  grid.position.y = 0.012
  scene.add(grid)

  // Jalur tengah berbentuk persegi panjang.
  const centerLane = new THREE.Mesh(
    new THREE.BoxGeometry(8.8, 0.018, 2.6),
    createMaterial(0x17243a, { roughness: 0.9 })
  )

  centerLane.position.set(0, 0.025, 0.35)
  scene.add(centerLane)

  // Back wall.
  const wall = new THREE.Mesh(
    new THREE.BoxGeometry(19, 4.2, 0.25),
    createMaterial(0x111827)
  )

  wall.position.set(0, 2.1, -7.1)
  wall.receiveShadow = true
  scene.add(wall)

  const neonBar = new THREE.Mesh(
    new THREE.BoxGeometry(9.5, 0.07, 0.07),
    new THREE.MeshStandardMaterial({
      color: 0x3b82f6,
      emissive: 0x3b82f6,
      emissiveIntensity: 1.4
    })
  )

  neonBar.position.set(0, 3.2, -6.94)
  scene.add(neonBar)

  // Tanaman dekorasi.
  const potMat = createMaterial(0x334155)
  const leafMat = createMaterial(0x15803d)

  const plantSpots = [
    [-8.0, -5.8],
    [8.0, -5.8],
    [-8.0, 5.8],
    [8.0, 5.8]
  ]

  for (const [x, z] of plantSpots) {
    const pot = new THREE.Mesh(
      new THREE.CylinderGeometry(0.3, 0.23, 0.48, 12),
      potMat
    )

    pot.position.set(x, 0.24, z)
    scene.add(pot)

    const foliage = new THREE.Mesh(
      new THREE.DodecahedronGeometry(0.42, 0),
      leafMat
    )

    foliage.position.set(x, 0.75, z)
    scene.add(foliage)
  }

  // Garis alur kerja.
  const linePoints = WORKFLOW_ORDER.map(name => {
    const def = STATION_DEFS.find(item => item.name === name)
    return new THREE.Vector3(def.pos[0], 0.045, def.pos[2])
  })

  const lineGeo = new THREE.BufferGeometry().setFromPoints(linePoints)

  const pathLine = new THREE.Line(
    lineGeo,
    new THREE.LineBasicMaterial({
      color: 0x3b82f6,
      transparent: true,
      opacity: 0.42
    })
  )

  scene.add(pathLine)

  // Data packet.
  packetMesh = new THREE.Mesh(
    new THREE.SphereGeometry(0.14, 16, 16),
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

  createManagerPatrol()
}

function initScene() {
  const container = containerRef.value
  if (!container) return

  const width = container.clientWidth || 800
  const height = container.clientHeight || 520

  scene = new THREE.Scene()
  scene.background = new THREE.Color(0x0b1120)
  scene.fog = new THREE.Fog(0x0b1120, 18, 36)

  camera = new THREE.PerspectiveCamera(46, width / height, 0.1, 100)
  camera.position.set(0, 10.5, 14.5)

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
  controls.minDistance = 6
  controls.maxDistance = 25
  controls.target.set(0, 0.65, 0)

  const hemi = new THREE.HemisphereLight(0xcbd5e1, 0x0f172a, 0.9)
  scene.add(hemi)

  const dirLight = new THREE.DirectionalLight(0xffffff, 1.35)
  dirLight.position.set(7, 13, 8)
  dirLight.castShadow = true
  dirLight.shadow.mapSize.width = 1024
  dirLight.shadow.mapSize.height = 1024
  dirLight.shadow.camera.near = 2
  dirLight.shadow.camera.far = 35
  dirLight.shadow.camera.left = -12
  dirLight.shadow.camera.right = 12
  dirLight.shadow.camera.top = 12
  dirLight.shadow.camera.bottom = -12
  scene.add(dirLight)

  const blueAccent = new THREE.PointLight(0x3b82f6, 1.8, 18)
  blueAccent.position.set(0, 4.2, -4.5)
  scene.add(blueAccent)

  createOfficeEnvironment()

  for (const def of STATION_DEFS) {
    createWorkstation(def)
  }

  renderer.domElement.addEventListener(
    'pointerdown',
    handlePointerDown
  )

  renderer.domElement.addEventListener(
    'pointermove',
    handlePointerMove
  )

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

  camera.position.set(0, 10.5, 14.5)
  controls.target.set(0, 0.65, 0)
  controls.update()
}

defineExpose({ resetCamera })

function updateLabelProjections() {
  const container = containerRef.value
  if (!container || !camera) return

  const width = container.clientWidth
  const height = container.clientHeight
  const projected = {}
  const worldVec = new THREE.Vector3()

  for (const def of STATION_DEFS) {
    const station = stationObjects[def.name]
    if (!station) continue

    worldVec.copy(station.anchorLocal)
    station.group.localToWorld(worldVec)
    worldVec.project(camera)

    if (worldVec.z > 1) continue

    projected[def.name] = {
      x: (worldVec.x * 0.5 + 0.5) * width,
      y: (-worldVec.y * 0.5 + 0.5) * height,
      status: stationStatuses.value[def.name] || 'idle',
      label: def.label
    }
  }

  labelPositions.value = projected
}

function animateManager(elapsed) {
  if (!managerPatrol || !managerPatrolPath) return

  // Manager terus berpatroli saat kantor aktif.
  const patrolSpeed = props.runStatus === 'running' ? 0.055 : 0.025
  const t = (elapsed * patrolSpeed) % 1

  const position = managerPatrolPath.getPointAt(t)
  const tangent = managerPatrolPath.getTangentAt(t)

  managerPatrol.position.set(position.x, 0, position.z)
  managerPatrol.rotation.y = Math.atan2(tangent.x, tangent.z)

  const walking = Math.sin(elapsed * 7.5)

  if (managerLeftArm) {
    managerLeftArm.rotation.x = walking * 0.48
  }

  if (managerRightArm) {
    managerRightArm.rotation.x = -walking * 0.48
  }

  if (managerLeftLeg) {
    managerLeftLeg.rotation.x = -walking * 0.38
  }

  if (managerRightLeg) {
    managerRightLeg.rotation.x = walking * 0.38
  }

  managerPatrol.position.y = Math.abs(walking) * 0.035
}

function animate() {
  animFrameId = requestAnimationFrame(animate)

  const elapsed = clock.getElapsedTime()
  const statuses = stationStatuses.value

  let activeAgentName = null

  for (const def of STATION_DEFS) {
    if (
      def.name !== 'manager' &&
      (statuses[def.name] || 'idle') === 'running'
    ) {
      activeAgentName = def.name
      break
    }
  }

  for (const def of STATION_DEFS) {
    const station = stationObjects[def.name]
    if (!station) continue

    const status = statuses[def.name] || 'idle'
    const isSelected = props.selectedAgent === def.name
    const statusColor = STATUS_COLORS[status] ?? STATUS_COLORS.idle

    station.beaconMat.color.setHex(statusColor)
    station.beaconMat.emissive.setHex(statusColor)
    station.screenMat.color.setHex(statusColor)
    station.screenMat.emissive.setHex(statusColor)

    station.ringMat.opacity = isSelected
      ? 0.8
      : status === 'running'
        ? 0.55
        : 0.16

    station.beacon.rotation.y = elapsed * 1.4
    station.zzzGroup.visible = false
    station.avatarGroup.rotation.z = 0
    station.leftArm.rotation.z = 0
    station.rightArm.rotation.z = 0

    if (status === 'running') {
      const pulse = 0.65 + 0.45 * Math.sin(elapsed * 6)

      station.ledMat.emissiveIntensity = 1.6
      station.screenMat.emissiveIntensity = pulse
      station.visorMat.emissiveIntensity = 1.5
      station.beacon.position.y = 1.92 + Math.sin(elapsed * 5) * 0.1

      station.avatarGroup.rotation.x =
        0.14 + Math.sin(elapsed * 4) * 0.05

      station.avatarGroup.position.set(
        Math.sin(elapsed * 2.6) * 0.045,
        0.5 + Math.abs(Math.sin(elapsed * 4.5)) * 0.055,
        -0.46
      )

      station.leftArm.rotation.x =
        -Math.PI / 2.5 + Math.sin(elapsed * 18) * 0.32

      station.rightArm.rotation.x =
        -Math.PI / 2.5 - Math.sin(elapsed * 18) * 0.32

      station.head.rotation.x =
        -0.05 + Math.sin(elapsed * 3.2) * 0.06

      if (def.name === 'manager' && activeAgentName) {
        const target = STATION_DEFS.find(
          item => item.name === activeAgentName
        )

        if (target) {
          const dx = target.pos[0] - def.pos[0]
          const dz = target.pos[2] - def.pos[2]
          const angle = Math.atan2(dx, dz)

          station.avatarGroup.rotation.y = angle * 0.45
          station.head.rotation.y =
            angle * 0.45 + Math.sin(elapsed * 2.5) * 0.12
        }
      } else {
        station.avatarGroup.rotation.y =
          Math.sin(elapsed * 2) * 0.14

        station.head.rotation.y =
          Math.sin(elapsed * 3) * 0.26
      }
    } else if (status === 'active_shift') {
      const scanWave = Math.sin(elapsed * 2.2)

      station.ledMat.emissiveIntensity = 1.15 + 0.3 * Math.sin(elapsed * 3.5)
      station.screenMat.emissiveIntensity = 0.65 + 0.25 * Math.sin(elapsed * 4.5)
      station.visorMat.emissiveIntensity = 1.25
      station.beacon.position.y = 1.9 + Math.sin(elapsed * 3) * 0.06

      station.avatarGroup.position.set(
        Math.sin(elapsed * 1.4) * 0.025,
        0.51 + Math.abs(Math.sin(elapsed * 2.8)) * 0.025,
        -0.48
      )
      station.avatarGroup.rotation.x = 0.08
      station.avatarGroup.rotation.y = scanWave * 0.16

      station.leftArm.rotation.x =
        -Math.PI / 2.7 + Math.sin(elapsed * 10) * 0.16
      station.rightArm.rotation.x =
        -Math.PI / 2.7 - Math.sin(elapsed * 10) * 0.16

      station.head.rotation.x = -0.02
      station.head.rotation.y = scanWave * 0.24
    } else if (status === 'dancing') {
      const beat = elapsed * 9.0
      const sway = elapsed * 4.5
      const discoHue = (elapsed * 0.25) % 1

      station.ledMat.color.setHSL(discoHue, 0.85, 0.6)
      station.ledMat.emissive.setHSL(discoHue, 0.85, 0.55)
      station.ledMat.emissiveIntensity = 1.1 + Math.abs(Math.sin(beat)) * 0.65
      station.screenMat.emissiveIntensity = 0.45 + Math.abs(Math.sin(beat)) * 0.3
      station.visorMat.emissiveIntensity = 1.2
      station.beacon.position.y = 1.98 + Math.abs(Math.sin(beat)) * 0.1
      station.beacon.rotation.y = elapsed * 3.8

      // Berdiri sambil joget-joget santai di area meja sampai shift berikutnya tiba
      station.avatarGroup.position.set(
        Math.sin(sway) * 0.18,
        0.9 + Math.abs(Math.sin(beat)) * 0.12,
        -0.62
      )
      station.avatarGroup.rotation.x = 0
      station.avatarGroup.rotation.y = Math.sin(sway) * 0.46
      station.avatarGroup.rotation.z = Math.sin(sway) * 0.14

      station.leftArm.rotation.x = -Math.PI * 0.62 + Math.sin(beat) * 0.55
      station.rightArm.rotation.x = -Math.PI * 0.62 - Math.sin(beat) * 0.55
      station.leftArm.rotation.z = -0.32 + Math.sin(sway) * 0.22
      station.rightArm.rotation.z = 0.32 + Math.sin(sway) * 0.22

      station.head.rotation.x = Math.sin(beat) * 0.12
      station.head.rotation.y = Math.sin(sway) * 0.28
    } else if (status === 'done' || status === 'completed') {
      const breath = Math.sin(elapsed * 1.6 + def.pos[0])

      station.ledMat.emissiveIntensity = 0.35
      station.screenMat.emissiveIntensity = 0.18
      station.visorMat.emissiveIntensity = 0.05
      station.beacon.position.y = 1.85

      station.avatarGroup.position.set(
        0,
        0.45 + breath * 0.015,
        -0.34
      )

      station.avatarGroup.rotation.x = 0.65 + breath * 0.03
      station.avatarGroup.rotation.y = 0.08

      station.leftArm.rotation.x = -Math.PI / 2
      station.rightArm.rotation.x = -Math.PI / 2

      station.head.rotation.x = 0.48 + breath * 0.04
      station.head.rotation.y = 0.18

      station.zzzGroup.visible = true

      station.zzzBubbles.forEach((bubble, index) => {
        const phase = (elapsed * 0.9 + index * 0.33) % 1

        bubble.position.y = phase * 0.6
        bubble.position.x =
          index * 0.1 + Math.sin(elapsed * 2 + index) * 0.04

        bubble.scale.setScalar(0.75 + phase * 0.55)
      })
    } else if (status === 'waiting_approval') {
      station.ledMat.emissiveIntensity =
        1.1 + 0.4 * Math.sin(elapsed * 4)

      station.screenMat.emissiveIntensity = 0.8
      station.visorMat.emissiveIntensity = 1
      station.beacon.position.y = 1.95 + Math.sin(elapsed * 3) * 0.1

      station.avatarGroup.position.set(0, 0.52, -0.52)
      station.avatarGroup.rotation.x = 0
      station.avatarGroup.rotation.y = Math.sin(elapsed * 1.4) * 0.2

      station.leftArm.rotation.x = -Math.PI / 3
      station.rightArm.rotation.x = -Math.PI / 3

      station.head.rotation.x = 0
      station.head.rotation.y = Math.sin(elapsed * 1.8) * 0.28
    } else if (status === 'failed' || status === 'rejected') {
      station.ledMat.emissiveIntensity = 1.2
      station.screenMat.emissiveIntensity = 0.9
      station.visorMat.emissiveIntensity = 0.6
      station.beacon.position.y = 1.82

      station.avatarGroup.position.set(0, 0.47, -0.52)
      station.avatarGroup.rotation.x = 0.15
      station.avatarGroup.rotation.y = 0

      station.head.rotation.x = 0.25
    } else {
      station.ledMat.emissiveIntensity = 0.35
      station.screenMat.emissiveIntensity = 0.25
      station.visorMat.emissiveIntensity = 0.45

      station.beacon.position.y =
        1.85 + Math.sin(elapsed * 1.2 + def.pos[0]) * 0.03

      station.leftArm.rotation.x = -Math.PI / 3.4
      station.rightArm.rotation.x = -Math.PI / 3.4

      station.avatarGroup.position.set(
        0,
        0.5 + Math.sin(elapsed * 1.5 + def.pos[2]) * 0.015,
        -0.52
      )

      station.avatarGroup.rotation.x = 0
      station.avatarGroup.rotation.y =
        Math.sin(elapsed * 0.6 + def.pos[0]) * 0.08

      station.head.rotation.x = 0
      station.head.rotation.y =
        Math.sin(elapsed * 0.8 + def.pos[0]) * 0.14
    }
  }

  animateManager(elapsed)

  // Animasi perpindahan data antar worker.
  if (packetMesh) {
    if (activeAgentName) {
      const index = WORKFLOW_ORDER.indexOf(activeAgentName)

      const previousName =
        index > 0 ? WORKFLOW_ORDER[index - 1] : 'research'

      const fromDef = STATION_DEFS.find(
        item => item.name === previousName
      )

      const toDef = STATION_DEFS.find(
        item => item.name === activeAgentName
      )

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
      const publishingDef = STATION_DEFS.find(
        item => item.name === 'publishing'
      )

      const managerDef = STATION_DEFS.find(
        item => item.name === 'manager'
      )

      if (publishingDef && managerDef) {
        packetMesh.visible = true

        const t = (elapsed * 0.55) % 1

        packetMesh.position.set(
          THREE.MathUtils.lerp(
            publishingDef.pos[0],
            managerDef.pos[0],
            t
          ),
          0.35 + Math.sin(t * Math.PI) * 0.7,
          THREE.MathUtils.lerp(
            publishingDef.pos[2],
            managerDef.pos[2],
            t
          )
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
  () => [props.tasks, props.runStatus, props.selectedAgent, props.socialAdminStatus],
  () => updateLabelProjections(),
  { deep: true }
)

onMounted(() => {
  initScene()
})

onBeforeUnmount(() => {
  if (animFrameId) {
    cancelAnimationFrame(animFrameId)
  }

  if (resizeObserver) {
    resizeObserver.disconnect()
  }

  if (renderer?.domElement) {
    renderer.domElement.removeEventListener(
      'pointerdown',
      handlePointerDown
    )

    renderer.domElement.removeEventListener(
      'pointermove',
      handlePointerMove
    )
  }

  controls?.dispose()

  if (renderer) {
    renderer.dispose()

    if (renderer.domElement?.parentNode) {
      renderer.domElement.parentNode.removeChild(renderer.domElement)
    }
  }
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
          {{
            info.status === 'dancing'
              ? '💃 Off-Shift (Joget)'
              : (info.status === 'done' || info.status === 'completed'
                  ? '💤 Tidur (Selesai)'
                  : (STATUS_LABELS[info.status] || info.status))
          }}
        </span>
      </button>
    </div>

    <div class="viewport-controls">
      <span class="viewport-hint">
        Drag: putar · Scroll: zoom · Klik meja: inspeksi output
      </span>

      <button
        type="button"
        class="cam-reset-btn"
        @click="resetCamera"
      >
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

.office-canvas :deep(canvas) {
  display: block;
  outline: none;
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
  border-radius: 8px;
  border: 1px solid #475569;
  background: rgba(15, 23, 42, 0.9);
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
  flex-shrink: 0;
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

.agent-badge.status-active_shift {
  border-color: #f43f5e;
}

.agent-badge.status-active_shift .badge-dot {
  background: #f43f5e;
  box-shadow: 0 0 8px #f43f5e;
}

.agent-badge.status-active_shift .badge-status {
  color: #fda4af;
}

.agent-badge.status-dancing {
  border-color: #a855f7;
}

.agent-badge.status-dancing .badge-dot {
  background: #a855f7;
  box-shadow: 0 0 8px #a855f7;
}

.agent-badge.status-dancing .badge-status {
  color: #d8b4fe;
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

  .agent-badge {
    font-size: 9px;
    padding: 4px 6px;
  }
}
</style>
