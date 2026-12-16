(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.PrevizEngine = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  function create(catalog) {
    catalog = catalog || {};



  // =========================================================================
  // 1. 27 STANDARD PERSPECTIVE PROJECTIONS + VECTOR BLENDING ENGINE
  // =========================================================================
  const DEG = Math.PI / 180;
  const RAD = 180 / Math.PI;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  // Each projection maps a camera-space unit direction (x, y, z) [z > 0 is forward, x right, y up]
  // to normalized projection coordinates { u, v } (in radians-scale where ~1.0 corresponds to ~57°),
  // or returns null if clipped/behind valid domain.
  const PROJECTIONS = [
    // --- Category 1: 直线与广角透视 (5) ---
    { id: 'rect_1pt', name: '一点透视 (1-Point)', cat: '直线与广角', defaultFov: 75, maxFov: 145,
      project: (x, y, z) => z <= 0.08 ? null : { u: x / z, v: y / z } },
    { id: 'rect_2pt', name: '两点透视 (2-Point)', cat: '直线与广角', defaultFov: 75, maxFov: 145,
      project: (x, y, z) => z <= 0.08 ? null : { u: x / z, v: y / z } },
    { id: 'rect_3pt', name: '三点透视 (3-Point)', cat: '直线与广角', defaultFov: 80, maxFov: 145,
      project: (x, y, z) => z <= 0.08 ? null : { u: x / z, v: y / z } },
    { id: 'pannini', name: '帕尼尼广角 (Pannini)', cat: '直线与广角', defaultFov: 120, maxFov: 210,
      project: (x, y, z) => {
        const lon = Math.atan2(x, z);
        const lat = Math.asin(clamp(y, -1, 1));
        const d = 1.0;
        const denom = d + Math.cos(lon);
        if (denom <= 0.12 || Math.abs(lon) > Math.PI * 0.78) return null;
        const s = (d + 1) / denom;
        const v = s * Math.tan(clamp(lat, -1.42, 1.42));
        if (Math.abs(v) > 8) return null;
        return { u: s * Math.sin(lon), v };
      }
    },
    { id: 'pannini_arch', name: '建筑广角帕尼尼 (Arch)', cat: '直线与广角', defaultFov: 110, maxFov: 190,
      project: (x, y, z) => {
        const lon = Math.atan2(x, z);
        const lat = Math.asin(clamp(y, -1, 1));
        const d = 0.55;
        const denom = d + Math.cos(lon);
        if (denom <= 0.15 || Math.abs(lon) > Math.PI * 0.68) return null;
        const s = (d + 1) / denom;
        const v = s * Math.tan(clamp(lat, -1.4, 1.4));
        if (Math.abs(v) > 8) return null;
        return { u: s * Math.sin(lon), v };
      }
    },

    // --- Category 2: 鱼眼与球面透视 (7) ---
    { id: 'stereographic', name: '五点/球极平面 (Stereographic)', cat: '鱼眼与球面', defaultFov: 150, maxFov: 310,
      project: (x, y, z) => {
        const theta = Math.acos(clamp(z, -1, 1));
        if (theta > Math.PI * 0.94) return null;
        const r2d = Math.hypot(x, y);
        if (r2d < 1e-7) return { u: 0, v: 0 };
        const r = 2 * Math.tan(theta * 0.5);
        return { u: (x / r2d) * r, v: (y / r2d) * r };
      }
    },
    { id: 'equidistant', name: '等距鱼眼 (Equidistant)', cat: '鱼眼与球面', defaultFov: 180, maxFov: 360,
      project: (x, y, z) => {
        const theta = Math.acos(clamp(z, -1, 1));
        const r2d = Math.hypot(x, y);
        if (r2d < 1e-7) return { u: 0, v: 0 };
        return { u: (x / r2d) * theta, v: (y / r2d) * theta };
      }
    },
    { id: 'equisolid', name: '等立体角鱼眼 (Equisolid)', cat: '鱼眼与球面', defaultFov: 180, maxFov: 360,
      project: (x, y, z) => {
        const theta = Math.acos(clamp(z, -1, 1));
        const r2d = Math.hypot(x, y);
        if (r2d < 1e-7) return { u: 0, v: 0 };
        const r = 2 * Math.sin(theta * 0.5);
        return { u: (x / r2d) * r, v: (y / r2d) * r };
      }
    },
    { id: 'ortho_sphere', name: '正交球面/水晶球 (Ortho)', cat: '鱼眼与球面', defaultFov: 180, maxFov: 180,
      project: (x, y, z) => {
        if (z < -0.02) return null;
        return { u: x, v: y };
      }
    },
    { id: 'thoby', name: '托比艺术鱼眼 (Thoby)', cat: '鱼眼与球面', defaultFov: 180, maxFov: 300,
      project: (x, y, z) => {
        const theta = Math.acos(clamp(z, -1, 1));
        if (theta > Math.PI * 0.9) return null;
        const r2d = Math.hypot(x, y);
        if (r2d < 1e-7) return { u: 0, v: 0 };
        const r = 1.47 * Math.sin(0.713 * theta);
        return { u: (x / r2d) * r, v: (y / r2d) * r };
      }
    },
    { id: 'six_point', name: '六点全向球面 (6-Point)', cat: '鱼眼与球面', defaultFov: 320, maxFov: 360,
      project: (x, y, z) => {
        const theta = Math.acos(clamp(z, -1, 1));
        const r2d = Math.hypot(x, y);
        if (r2d < 1e-7) return { u: 0, v: 0 };
        const r = theta * 0.72 + 0.55 * Math.sin(theta * 0.5);
        return { u: (x / r2d) * r, v: (y / r2d) * r };
      }
    },
    { id: 'tiny_planet', name: '小行星透视 (Tiny Planet)', cat: '鱼眼与球面', defaultFov: 260, maxFov: 340,
      project: (x, y, z) => {
        // Rotate camera down 90 deg internally for planet effect
        const nx = x, ny = -z, nz = y;
        const theta = Math.acos(clamp(nz, -1, 1));
        if (theta > Math.PI * 0.92) return null;
        const r2d = Math.hypot(nx, ny);
        if (r2d < 1e-7) return { u: 0, v: 0 };
        const r = 1.6 * Math.tan(theta * 0.48);
        return { u: (nx / r2d) * r, v: (ny / r2d) * r };
      }
    },

    // --- Category 3: 柱面与全景透视 (6) ---
    { id: 'cyl_h', name: '四点水平柱面 (4-Pt Horiz)', cat: '柱面与全景', defaultFov: 150, maxFov: 360,
      project: (x, y, z) => {
        const lon = Math.atan2(x, z);
        const horiz = Math.hypot(x, z);
        if (horiz < 0.08) return null;
        const v = y / horiz;
        if (Math.abs(v) > 5.5) return null;
        return { u: lon, v };
      }
    },
    { id: 'cyl_v', name: '四点垂直柱面 (4-Pt Vert)', cat: '柱面与全景', defaultFov: 150, maxFov: 360,
      project: (x, y, z) => {
        const lat = Math.atan2(y, z);
        const vert = Math.hypot(y, z);
        if (vert < 0.08) return null;
        const u = x / vert;
        if (Math.abs(u) > 5.5) return null;
        return { u, v: lat };
      }
    },
    { id: 'equirect', name: '等距全景展开 (Equirect 360°)', cat: '柱面与全景', defaultFov: 240, maxFov: 360,
      project: (x, y, z) => ({ u: Math.atan2(x, z), v: Math.asin(clamp(y, -1, 1)) })
    },
    { id: 'mercator', name: '墨卡托柱面 (Mercator)', cat: '柱面与全景', defaultFov: 200, maxFov: 360,
      project: (x, y, z) => {
        const lat = Math.asin(clamp(y, -0.995, 0.995));
        if (Math.abs(lat) > 1.42) return null;
        return { u: Math.atan2(x, z), v: Math.log(Math.tan(Math.PI / 4 + lat / 2)) };
      }
    },
    { id: 'lambert_cyl', name: '兰伯特等积柱面 (Lambert)', cat: '柱面与全景', defaultFov: 220, maxFov: 360,
      project: (x, y, z) => ({ u: Math.atan2(x, z), v: y })
    },
    { id: 'miller', name: '米勒柱面透视 (Miller)', cat: '柱面与全景', defaultFov: 220, maxFov: 360,
      project: (x, y, z) => {
        const lat = Math.asin(clamp(y, -1, 1));
        return { u: Math.atan2(x, z), v: 1.25 * Math.log(Math.tan(Math.PI / 4 + 0.4 * lat)) };
      }
    },

    // --- Category 4: 伪柱面与艺术曲面 (5) ---
    { id: 'aitoff', name: '艾托夫椭圆全景 (Aitoff)', cat: '伪柱面与艺术', defaultFov: 260, maxFov: 360,
      project: (x, y, z) => {
        const lon = Math.atan2(x, z);
        const lat = Math.asin(clamp(y, -1, 1));
        const alpha = Math.acos(clamp(Math.cos(lat) * Math.cos(lon * 0.5), -1, 1));
        const sinc = alpha < 1e-6 ? 1 : Math.sin(alpha) / alpha;
        return { u: (2 * Math.cos(lat) * Math.sin(lon * 0.5)) / sinc, v: Math.sin(lat) / sinc };
      }
    },
    { id: 'hammer', name: '哈默等积椭圆 (Hammer)', cat: '伪柱面与艺术', defaultFov: 260, maxFov: 360,
      project: (x, y, z) => {
        const lon = Math.atan2(x, z);
        const lat = Math.asin(clamp(y, -1, 1));
        const denom = Math.sqrt(Math.max(1e-6, 1 + Math.cos(lat) * Math.cos(lon * 0.5)));
        return { u: (2 * Math.SQRT2 * Math.cos(lat) * Math.sin(lon * 0.5)) / denom, v: (Math.SQRT2 * Math.sin(lat)) / denom };
      }
    },
    { id: 'sinusoidal', name: '正弦曲面透视 (Sinusoidal)', cat: '伪柱面与艺术', defaultFov: 260, maxFov: 360,
      project: (x, y, z) => {
        const lon = Math.atan2(x, z);
        const lat = Math.asin(clamp(y, -1, 1));
        return { u: lon * Math.cos(lat), v: lat };
      }
    },
    { id: 'mollweide', name: '摩尔魏特椭圆 (Mollweide)', cat: '伪柱面与艺术', defaultFov: 260, maxFov: 360,
      project: (x, y, z) => {
        const lon = Math.atan2(x, z);
        const lat = Math.asin(clamp(y, -1, 1));
        // Fast Newton solve for 2t + sin(2t) = pi*sin(lat)
        let t = lat;
        const target = Math.PI * Math.sin(lat);
        for (let i = 0; i < 4; i++) {
          const dt = (2 * t + Math.sin(2 * t) - target) / (2 + 2 * Math.cos(2 * t) + 1e-5);
          t -= dt;
        }
        return { u: (2 * Math.SQRT2 / Math.PI) * lon * Math.cos(t), v: Math.SQRT2 * Math.sin(t) };
      }
    },
    { id: 'dual_fisheye', name: '双半球鱼眼 (Dual 180°)', cat: '伪柱面与艺术', defaultFov: 260, maxFov: 360,
      project: (x, y, z) => {
        if (z >= 0) {
          const theta = Math.acos(clamp(z, -1, 1));
          const r2d = Math.hypot(x, y);
          const r = r2d < 1e-7 ? 0 : (theta / (Math.PI * 0.5));
          return { u: -1.12 + (r2d < 1e-7 ? 0 : (x / r2d) * r), v: r2d < 1e-7 ? 0 : (y / r2d) * r, hemi: 0 };
        } else {
          const theta = Math.acos(clamp(-z, -1, 1));
          const r2d = Math.hypot(-x, y);
          const r = r2d < 1e-7 ? 0 : (theta / (Math.PI * 0.5));
          return { u: 1.12 + (r2d < 1e-7 ? 0 : (-x / r2d) * r), v: r2d < 1e-7 ? 0 : (y / r2d) * r, hemi: 1 };
        }
      }
    },

    // --- Category 5: 平行、轴测与特殊畸变 (4) ---
    { id: 'axon_iso', name: '等轴测平行 (Isometric)', cat: '平行与畸变', defaultFov: 80, maxFov: 180, isParallel: true,
      project: (x, y, z) => ({ u: x, v: y }) },
    { id: 'oblique', name: '斜二测/骑士透视 (Oblique)', cat: '平行与畸变', defaultFov: 80, maxFov: 180, isParallel: true,
      project: (x, y, z) => ({ u: x + 0.45 * z, v: y + 0.45 * z }) },
    { id: 'barrel', name: '桶形广角混合 (Barrel Lens)', cat: '平行与畸变', defaultFov: 115, maxFov: 220,
      project: (x, y, z) => {
        const theta = Math.acos(clamp(z, -1, 1));
        if (theta > Math.PI * 0.78) return null;
        const r2d = Math.hypot(x, y);
        if (r2d < 1e-7) return { u: 0, v: 0 };
        const r = Math.tan(theta * 0.68) / 0.68;
        return { u: (x / r2d) * r, v: (y / r2d) * r };
      }
    },
    { id: 'pincushion', name: '枕形反曲透视 (Pincushion)', cat: '平行与畸变', defaultFov: 70, maxFov: 130,
      project: (x, y, z) => {
        if (z <= 0.18) return null;
        const u0 = x / z, v0 = y / z;
        const r2 = u0 * u0 + v0 * v0;
        const k = 1 + 0.24 * Math.min(r2, 4);
        return { u: u0 * k, v: v0 * k };
      }
    }
  ];

  const PROJ_MAP = Object.fromEntries(PROJECTIONS.map(p => [p.id, p]));
  const POSE_NAME_MAP = Object.fromEntries((catalog.poses && catalog.poses.legacy || []).map(p => [p.id, p.name]));
  const LEGACY_POSE_PARAMS = {};
  (catalog.poses && catalog.poses.legacy || []).forEach(p => { if (Array.isArray(p.params) && p.params.length >= 14) LEGACY_POSE_PARAMS[p.id] = p.params.slice(); });
  if (!LEGACY_POSE_PARAMS.stand) LEGACY_POSE_PARAMS.stand = [0,0,3,0,0,3,0,4,6,-12,4,6,-12,0];
  function refreshProjectionCatalog(cat) {
    const list = (cat && cat.projections) || [];
    for (const p of PROJECTIONS) {
      const m = list.find(x => x.id === p.id);
      if (m) {
        p.name = m.name; p.cat = m.cat; p.defaultFov = m.defaultFov; p.maxFov = m.maxFov;
        p.isParallel = !!m.isParallel; p.cue = m.cue || DISTORTION_CUES[p.id] || 'custom perspective projection';
      } else if (!p.cue) p.cue = DISTORTION_CUES[p.id] || 'custom perspective projection';
    }
  }
  

  const DISTORTION_CUES = {
    rect_1pt: 'strict straight lines, single central vanishing point, classic 1-point depth',
    rect_2pt: 'strict vertical lines, two-point horizon convergence, architectural clarity',
    rect_3pt: 'dramatic 3-point rectilinear convergence, strong vertical tilt',
    pannini: 'verticals stay straight, dramatic wide horizontal sweep without edge stretch',
    pannini_arch: 'straight architectural verticals, gentle wide-angle horizontal expansion',
    stereographic: 'conformal 5-point fisheye curve, circles stay circular, bold foreground expansion',
    equidistant: 'strong circular barrel curve at frame edges, wide 180°+ fisheye sweep',
    equisolid: 'natural camera fisheye curvature, smooth equal-solid-angle edge compression',
    ortho_sphere: 'crystal-ball hemisphere distortion, dramatic compression near circular rim',
    thoby: 'artistic 10.5mm fisheye curvature with lively mid-frame expansion',
    six_point: 'extreme 6-point spherical panorama wrapping all axes into dramatic curves',
    tiny_planet: 'inverted stereographic little-planet wrap radiating from center',
    cyl_h: 'vertical lines stay straight while horizontal lines bow smoothly across wide sweep',
    cyl_v: 'horizontal lines stay straight while vertical lines curve toward zenith and nadir',
    equirect: '360° equirectangular panorama wrap, sinusoidal horizon and vertical bowing',
    mercator: 'conformal cylindrical sweep with stretched poles and straight verticals',
    lambert_cyl: 'cylindrical panorama with compressed vertical extremes',
    miller: 'balanced cylindrical wide-field curvature with moderate pole stretch',
    aitoff: 'elliptical panoramic curve with organic bending on both horizontal and vertical axes',
    hammer: 'equal-area elliptical oval sweep with smooth radial falloff',
    sinusoidal: 'curved meridian convergence toward top and bottom poles',
    mollweide: 'classic elliptical global perspective wrapping background smoothly',
    dual_fisheye: 'split dual-hemisphere 180° front-and-back circular fisheye view',
    axon_iso: 'parallel isometric projection, zero perspective foreshortening',
    oblique: 'parallel oblique cabinet projection, flat front plane with 45° receding depth',
    barrel: 'subtle artistic barrel lens curvature, warm wide-angle feel',
    pincushion: 'concave pincushion lens pull, inward-bending edges'
  };

  {
    const metaList = (catalog && catalog.projections) || [];
    if (metaList.length) {
      const implIds = new Set(PROJECTIONS.map(p => p.id));
      for (const m of metaList) if (!implIds.has(m.id)) throw new Error('投影元数据缺少实现：' + m.id);
    }
  }
  refreshProjectionCatalog(catalog);

  // =========================================================================
  // 2. APPLICATION STATE
  // =========================================================================
  function _defaultState() { return {
    canvasMode: 'sphere', // 'sphere' | '3d'
    tool: 'orbit',        // 'orbit' | 'brush' | 'line' | 'eraser'
    snapAxis: false,
    projA: 'stereographic',
    projB: 'rect_3pt',
    blendEnabled: false,
    blendWeight: 0,
    morphPlaying: false,

    // Camera
    fov: 150,
    yaw: 18,
    pitch: -12,
    roll: 0,
    camDist: 6.5,
    orbitTarget: { x: 0, y: 0, z: 0 },
    camMode: 'orbit', // 'orbit' | 'free'
    freeCamPos: { x: 0, y: -0.95, z: -4.5 },
    clampAboveGround: true,

    // Theme & Colors (Default: Eye-friendly Deep Dark Studio!)
    paperBg: '#0b1120',
    isDark: true,
    colors: {
      x: '#fb7185',
      y: '#34d399',
      z: '#38bdf8',
      horizon: '#fbbf24',
      fov: '#f97316',
      diag: '#c084fc'
    },
    show: {
      x: true, y: true, z: true,
      horizon: true, fovRings: true, diag: false, vp: true,
      cubes: true, cubeSolid: true, groundGrid: true, shadow: true, thirds: false, centerCross: true
    },
    gridDensity: 12,
    gridOpacity: 0.42,
    gridWidth: 1.0,

    // 3D Reference Scene (Mutable & Movable Objects + Human Mannequins!)
    scenePreset: 'nine',
    sceneObjects: [],
    selectedObjectId: null,
    selectedObjectIds: [],
    nextObjUid: 1,
    cubeOpacity: 0.65,
    cropRatio: 'moss',

    // Drawing
    strokeColor: '#f8fafc',
    brushSize: 2.5,
    sphereStrokes: [], // Array of { color, width, points: [{x,y,z}] }
    strokes3D: [],     // Array of { color, width, plane, points: [{x,y,z}] }
    redoStack: [],

    // 3D Working Plane
    activePlane: 'xz', // 'xz' (floor Y=offset), 'xy' (front Z=offset), 'yz' (side X=offset)
    planeOffset: -1.0,

    // MOSS Key Light (clockDeg: 0=12:00 backlight, 90=3:00 right, 180=6:00 front, 270=9:00 left)
    lightClockDeg: 300, // 10:00 left rim-back
    lightElevDeg: 16,
    lightShape: 'directional_sun', // directional_sun | window_slit | overhead_strip | point_bulb | overcast_diffused | practical_lamp | neon_sign | backlight_rim
    lightIntensity: 'medium',      // low | medium | medium_high | harsh
    lightHardness: '',             // '' (auto from shape) | crisp_edge | soft_penumbra | soft_wrap
    lightColorTemp: 'neutral',     // neutral | warm_late_afternoon | cool_fluorescent | warm_tungsten | cool_overcast | amber_dusk

    // MOSS 2D Layout Overlay Boxes (normalized 0..1 coords in canvas)
    layout2dBoxes: [],
    showBboxOverlay: false,
    poseStudioOpen: false,
    mirrorPose: false,
    gizmoMode: 'move', // 'move' | 'rotate' | 'scale'
    selectedJointKey: 'lArm_mid',
    sceneUndoStack: [],
    sceneRedoStack: [],
    customPoses: [],
    poseLibCat: 'all',

    // Reference Image
    refImg: null,
    refOpacity: 0.4
  }; }
  let state = _defaultState();

  // =========================================================================
  // 3. MATH: ROTATION MATRIX, PROJECTION, UNPROJECTION
  // =========================================================================
  function getCameraBasis(yawDeg, pitchDeg, rollDeg) {
    const y = yawDeg * DEG, p = pitchDeg * DEG, r = rollDeg * DEG;
    const cy = Math.cos(y), sy = Math.sin(y);
    const cp = Math.cos(p), sp = Math.sin(p);
    const cr = Math.cos(r), sr = Math.sin(r);

    // Forward, Right, Up in world coordinates
    // World: X right, Y up, Z forward
    // Apply Yaw (around Y), then Pitch (around local X), then Roll (around local Z)
    const fx = sy * cp, fy = sp, fz = cy * cp;
    const rx0 = cy, ry0 = 0, rz0 = -sy;
    const ux0 = -sy * sp, uy0 = cp, uz0 = -cy * sp;

    const rx = rx0 * cr + ux0 * sr;
    const ry = ry0 * cr + uy0 * sr;
    const rz = rz0 * cr + uz0 * sr;

    const ux = ux0 * cr - rx0 * sr;
    const uy = uy0 * cr - ry0 * sr;
    const uz = uz0 * cr - rz0 * sr;

    return {
      right: { x: rx, y: ry, z: rz },
      up: { x: ux, y: uy, z: uz },
      fwd: { x: fx, y: fy, z: fz }
    };
  }

  const GROUND_Y = -1.45;

  function getCameraPosition(basis) {
    if (state.camMode === 'free') {
      const y = state.clampAboveGround ? Math.max(GROUND_Y + 0.06, state.freeCamPos.y) : state.freeCamPos.y;
      return { x: state.freeCamPos.x, y, z: state.freeCamPos.z };
    }
    const t = state.orbitTarget;
    return {
      x: t.x - basis.fwd.x * state.camDist,
      y: t.y - basis.fwd.y * state.camDist,
      z: t.z - basis.fwd.z * state.camDist
    };
  }

  function worldToCam(v, basis) {
    return {
      x: v.x * basis.right.x + v.y * basis.right.y + v.z * basis.right.z,
      y: v.x * basis.up.x + v.y * basis.up.y + v.z * basis.up.z,
      z: v.x * basis.fwd.x + v.y * basis.fwd.y + v.z * basis.fwd.z
    };
  }

  function camToWorld(v, basis) {
    return {
      x: v.x * basis.right.x + v.y * basis.up.x + v.z * basis.fwd.x,
      y: v.x * basis.right.y + v.y * basis.up.y + v.z * basis.fwd.y,
      z: v.x * basis.right.z + v.y * basis.up.z + v.z * basis.fwd.z
    };
  }

  function projectCamDir(cx, cy, cz) {
    const pA = PROJ_MAP[state.projA];
    if (!state.blendEnabled || state.blendWeight <= 0.001) {
      return pA.project(cx, cy, cz);
    }
    const pB = PROJ_MAP[state.projB];
    if (state.blendWeight >= 0.999) {
      return pB.project(cx, cy, cz);
    }
    const a = pA.project(cx, cy, cz);
    const b = pB.project(cx, cy, cz);
    if (!a || !b) return null;
    const w = state.blendWeight;
    return { u: a.u * (1 - w) + b.u * w, v: a.v * (1 - w) + b.v * w };
  }

  function getScaleFactor(width, height) {
    const minDim = Math.min(width, height);
    const halfFovRad = (clamp(state.fov, 15, 360) * 0.5) * DEG;
    // Measure reference radius at half-FOV along +X from center
    const sx = Math.sin(halfFovRad);
    const cz = Math.cos(halfFovRad);
    let refR = 1.0;
    const pA = PROJ_MAP[state.projA];
    if (pA.isParallel && !state.blendEnabled) {
      return (minDim * 0.42) / (state.fov / 75);
    }
    const sample = projectCamDir(sx, 0, cz);
    if (sample && Number.isFinite(sample.u) && Math.abs(sample.u) > 0.05) {
      refR = Math.abs(sample.u);
    } else {
      refR = Math.max(0.25, halfFovRad);
    }
    return (minDim * 0.44) / Math.min(refR, 4.5);
  }

  const UNIT_CIRCLE_STEPS = 96;
  const UNIT_CIRCLE_COS = new Float64Array(UNIT_CIRCLE_STEPS + 1);
  const UNIT_CIRCLE_SIN = new Float64Array(UNIT_CIRCLE_STEPS + 1);
  for (let i = 0; i <= UNIT_CIRCLE_STEPS; i++) {
    const a = (i / UNIT_CIRCLE_STEPS) * Math.PI * 2;
    UNIT_CIRCLE_COS[i] = Math.cos(a);
    UNIT_CIRCLE_SIN[i] = Math.sin(a);
  }

  function projectWorldDirToScreen(wx, wy, wz, basis, cx0, cy0, scale) {
    const br = basis.right, bu = basis.up, bf = basis.fwd;
    const cx = wx * br.x + wy * br.y + wz * br.z;
    const cy = wx * bu.x + wy * bu.y + wz * bu.z;
    const cz = wx * bf.x + wy * bf.y + wz * bf.z;
    const len = Math.hypot(cx, cy, cz) || 1;
    const inv = 1 / len;
    const p = projectCamDir(cx * inv, cy * inv, cz * inv);
    if (!p || !Number.isFinite(p.u) || !Number.isFinite(p.v)) return null;
    return { x: cx0 + p.u * scale, y: cy0 - p.v * scale, hemi: p.hemi };
  }

  function projectWorldPointToScreen(pt, basis, cx0, cy0, scale, cachedCamPos = null) {
    const pA = PROJ_MAP[state.projA];
    const br = basis.right, bu = basis.up, bf = basis.fwd;
    if (pA.isParallel && !state.blendEnabled) {
      const cx = pt.x * br.x + pt.y * br.y + pt.z * br.z;
      const cy = pt.x * bu.x + pt.y * bu.y + pt.z * bu.z;
      const cz = pt.x * bf.x + pt.y * bf.y + pt.z * bf.z;
      const p = pA.project(cx, cy, cz);
      const s = scale * 0.24;
      return { x: cx0 + p.u * s, y: cy0 - p.v * s, depth: cz };
    }
    const camPos = cachedCamPos || getCameraPosition(basis);
    const rx = pt.x - camPos.x, ry = pt.y - camPos.y, rz = pt.z - camPos.z;
    const cx = rx * br.x + ry * br.y + rz * br.z;
    const cy = rx * bu.x + ry * bu.y + rz * bu.z;
    const cz = rx * bf.x + ry * bf.y + rz * bf.z;
    const dist = Math.hypot(cx, cy, cz);
    if (dist < 0.05) return null;
    const inv = 1 / dist;
    const p = projectCamDir(cx * inv, cy * inv, cz * inv);
    if (!p || !Number.isFinite(p.u) || !Number.isFinite(p.v)) return null;
    return { x: cx0 + p.u * scale, y: cy0 - p.v * scale, depth: cz, hemi: p.hemi };
  }

  // Universal Numerical Unprojection (Screen (sx, sy) -> World Unit Direction Vector)
  // Uses Gauss-Newton on spherical angles (lon, lat) so it works for ALL 27 projections + ALL blends!
  function unprojectScreenToCamDir(sx, sy, cx0, cy0, scale) {
    const tu = (sx - cx0) / scale;
    const tv = (cy0 - sy) / scale;

    // Special fast case for dual_fisheye
    if (state.projA === 'dual_fisheye' && (!state.blendEnabled || state.blendWeight < 0.01)) {
      const isRight = tu >= 0;
      const du = isRight ? (tu - 1.12) : (tu + 1.12);
      const dv = tv;
      const r = Math.hypot(du, dv);
      if (r > 1.02) return null;
      const theta = r * Math.PI * 0.5;
      const st = Math.sin(theta), ct = Math.cos(theta);
      const ux = r < 1e-6 ? 0 : du / r, uy = r < 1e-6 ? 0 : dv / r;
      return isRight ? { x: -ux * st, y: uy * st, z: -ct } : { x: ux * st, y: uy * st, z: ct };
    }

    // Initial guess via equidistant/stereographic heuristic
    let lon = clamp(tu * 0.75, -Math.PI * 0.95, Math.PI * 0.95);
    let lat = clamp(tv * 0.75, -Math.PI * 0.48, Math.PI * 0.48);

    const eps = 1e-4;
    for (let iter = 0; iter < 12; iter++) {
      const cl = Math.cos(lat), sl = Math.sin(lat);
      const cx = cl * Math.sin(lon), cy = sl, cz = cl * Math.cos(lon);
      const p0 = projectCamDir(cx, cy, cz);
      if (!p0) { lon *= 0.6; lat *= 0.6; continue; }
      const eu = p0.u - tu, ev = p0.v - tv;
      if (eu * eu + ev * ev < 1e-9) {
        return { x: cx, y: cy, z: cz };
      }
      // Finite difference Jacobian
      const pLon = projectCamDir(cl * Math.sin(lon + eps), sl, cl * Math.cos(lon + eps));
      const pLat = projectCamDir(Math.cos(lat + eps) * Math.sin(lon), Math.sin(lat + eps), Math.cos(lat + eps) * Math.cos(lon));
      if (!pLon || !pLat) break;
      const j00 = (pLon.u - p0.u) / eps, j01 = (pLat.u - p0.u) / eps;
      const j10 = (pLon.v - p0.v) / eps, j11 = (pLat.v - p0.v) / eps;
      const det = j00 * j11 - j01 * j10;
      if (Math.abs(det) < 1e-8) break;
      const dLon = (j11 * eu - j01 * ev) / det;
      const dLat = (-j10 * eu + j00 * ev) / det;
      lon = clamp(lon - clamp(dLon, -0.5, 0.5), -Math.PI, Math.PI);
      lat = clamp(lat - clamp(dLat, -0.5, 0.5), -Math.PI * 0.499, Math.PI * 0.499);
    }
    const cl = Math.cos(lat), sl = Math.sin(lat);
    const res = { x: cl * Math.sin(lon), y: sl, z: cl * Math.cos(lon) };
    const check = projectCamDir(res.x, res.y, res.z);
    if (!check || Math.hypot(check.u - tu, check.v - tv) > 0.15) return null;
    return res;
  }

  // Intersect screen ray with active 3D working plane
  function screenTo3DPlanePoint(sx, sy, basis, cx0, cy0, scale) {
    const pA = PROJ_MAP[state.projA];
    const off = state.planeOffset;

    if (pA.isParallel && !state.blendEnabled) {
      const s = scale * 0.24;
      const u = (sx - cx0) / s;
      const v = (cy0 - sy) / s;
      // Ray origin on camera plane, direction = basis.fwd
      const ro = {
        x: basis.right.x * u + basis.up.x * v - basis.fwd.x * 10,
        y: basis.right.y * u + basis.up.y * v - basis.fwd.y * 10,
        z: basis.right.z * u + basis.up.z * v - basis.fwd.z * 10
      };
      const rd = basis.fwd;
      return intersectRayPlane(ro, rd, state.activePlane, off);
    }

    const camDir = unprojectScreenToCamDir(sx, sy, cx0, cy0, scale);
    if (!camDir) return null;
    const rd = camToWorld(camDir, basis);
    const ro = getCameraPosition(basis);
    return intersectRayPlane(ro, rd, state.activePlane, off);
  }

  function intersectRayPlane(ro, rd, plane, off) {
    let t = 0;
    if (plane === 'xz') { // Y = off
      if (Math.abs(rd.y) < 1e-5) return null;
      t = (off - ro.y) / rd.y;
    } else if (plane === 'xy') { // Z = off
      if (Math.abs(rd.z) < 1e-5) return null;
      t = (off - ro.z) / rd.z;
    } else { // yz: X = off
      if (Math.abs(rd.x) < 1e-5) return null;
      t = (off - ro.x) / rd.x;
    }
    if (t < 0.1 || t > 60) return null;
    return { x: ro.x + rd.x * t, y: ro.y + rd.y * t, z: ro.z + rd.z * t };
  }

  // =========================================================================
  // 4. MUTABLE 3D SCENE OBJECTS & ARTICULATED BOX HUMAN MANNEQUIN
  // =========================================================================
  function rotVec(v, rxDeg, ryDeg, rzDeg) {
    let { x, y, z } = v;
    if (rxDeg) {
      const c = Math.cos(rxDeg * DEG), s = Math.sin(rxDeg * DEG);
      const ny = y * c - z * s, nz = y * s + z * c;
      y = ny; z = nz;
    }
    if (rzDeg) {
      const c = Math.cos(rzDeg * DEG), s = Math.sin(rzDeg * DEG);
      const nx = x * c - y * s, ny = x * s + y * c;
      x = nx; y = ny;
    }
    if (ryDeg) {
      const c = Math.cos(ryDeg * DEG), s = Math.sin(ryDeg * DEG);
      const nx = x * c + z * s, nz = -x * s + z * c;
      x = nx; z = nz;
    }
    return { x, y, z };
  }

  function buildOrientedBox(objId, localCenter, size, localRot, worldOrigin, worldRot, worldScale) {
    const [wrx, wry, wrz] = Array.isArray(worldRot) ? worldRot : [0, worldRot || 0, 0];
    const hx = size[0] * 0.5, hy = size[1] * 0.5, hz = size[2] * 0.5;
    const rawVerts = [
      { x: -hx, y: -hy, z: -hz }, { x: hx, y: -hy, z: -hz },
      { x: hx, y: hy, z: -hz },   { x: -hx, y: hy, z: -hz },
      { x: -hx, y: -hy, z: hz },  { x: hx, y: -hy, z: hz },
      { x: hx, y: hy, z: hz },    { x: -hx, y: hy, z: hz }
    ];
    const verts = rawVerts.map(v => {
      const r1 = rotVec(v, localRot[0], localRot[1], localRot[2]);
      const shifted = {
        x: (r1.x + localCenter[0]) * worldScale,
        y: (r1.y + localCenter[1]) * worldScale,
        z: (r1.z + localCenter[2]) * worldScale
      };
      const r2 = rotVec(shifted, wrx, wry, wrz);
      return { x: r2.x + worldOrigin.x, y: r2.y + worldOrigin.y, z: r2.z + worldOrigin.z };
    });
    const rawFaces = [
      { idx: [0, 1, 2, 3], axis: 'z', n: { x: 0, y: 0, z: -1 } },
      { idx: [5, 4, 7, 6], axis: 'z', n: { x: 0, y: 0, z: 1 } },
      { idx: [4, 0, 3, 7], axis: 'x', n: { x: -1, y: 0, z: 0 } },
      { idx: [1, 5, 6, 2], axis: 'x', n: { x: 1, y: 0, z: 0 } },
      { idx: [3, 2, 6, 7], axis: 'y', n: { x: 0, y: 1, z: 0 } },
      { idx: [4, 5, 1, 0], axis: 'y', n: { x: 0, y: -1, z: 0 } }
    ];
    const faces = rawFaces.map(f => {
      const n1 = rotVec(f.n, localRot[0], localRot[1], localRot[2]);
      const n2 = rotVec(n1, wrx, wry, wrz);
      return { idx: f.idx, axis: f.axis, n: n2 };
    });
    return { objId, verts, faces };
  }

  // Built-in 32-Pose 3D Library (SFW standard illustration & storyboard poses, all editable via 360° ball joints!)
  let POSE_LIBRARY = (catalog.poses && catalog.poses.library || []).map(p => ({...p}));

  function defaultJoints() {
    return {
      headYaw: 0, headPitch: 0, headRoll: 0,
      torsoPitch: 0, torsoRoll: 0, torsoYaw: 0,
      lArmPitch: 0, lArmSpread: 0, lArmTwist: 0, lElbow: 0, lElbowSwing: 0,
      rArmPitch: 0, rArmSpread: 0, rArmTwist: 0, rElbow: 0, rElbowSwing: 0,
      lLegPitch: 0, lLegSpread: 0, lLegTwist: 0, lKnee: 0, lKneeSwing: 0,
      rLegPitch: 0, rLegSpread: 0, rLegTwist: 0, rKnee: 0, rKneeSwing: 0
    };
  }

  // 3x3 Hierarchical Bone Matrix Helpers (True Parent-Child FK Chain!)
  function matMul3(a, b) {
    return [
      a[0]*b[0] + a[1]*b[3] + a[2]*b[6], a[0]*b[1] + a[1]*b[4] + a[2]*b[7], a[0]*b[2] + a[1]*b[5] + a[2]*b[8],
      a[3]*b[0] + a[4]*b[3] + a[5]*b[6], a[3]*b[1] + a[4]*b[4] + a[5]*b[7], a[3]*b[2] + a[4]*b[5] + a[5]*b[8],
      a[6]*b[0] + a[7]*b[3] + a[8]*b[6], a[6]*b[1] + a[7]*b[4] + a[8]*b[7], a[6]*b[2] + a[7]*b[5] + a[8]*b[8]
    ];
  }
  function matVec3(m, v) {
    return {
      x: m[0]*v.x + m[1]*v.y + m[2]*v.z,
      y: m[3]*v.x + m[4]*v.y + m[5]*v.z,
      z: m[6]*v.x + m[7]*v.y + m[8]*v.z
    };
  }
  function matEuler(rxDeg, ryDeg, rzDeg) {
    const cx = Math.cos(rxDeg * DEG), sx = Math.sin(rxDeg * DEG);
    const cy = Math.cos(ryDeg * DEG), sy = Math.sin(ryDeg * DEG);
    const cz = Math.cos(rzDeg * DEG), sz = Math.sin(rzDeg * DEG);
    const mx = [1, 0, 0,  0, cx, -sx,  0, sx, cx];
    const my = [cy, 0, sy,  0, 1, 0,  -sy, 0, cy];
    const mz = [cz, -sz, 0,  sz, cz, 0,  0, 0, 1];
    return matMul3(matMul3(my, mx), mz);
  }
  function childBone(parent, off, rx, ry, rz) {
    const dp = matVec3(parent.m, { x: off[0], y: off[1], z: off[2] });
    return {
      p: { x: parent.p.x + dp.x, y: parent.p.y + dp.y, z: parent.p.z + dp.z },
      m: matMul3(parent.m, matEuler(rx, ry, rz))
    };
  }
  function buildBoneBox(objId, bone, localCenter, size, scale, worldOrigin, isHead = false) {
    const hx = size[0] * 0.5, hy = size[1] * 0.5, hz = size[2] * 0.5;
    const rawVerts = [
      { x: -hx, y: -hy, z: -hz }, { x: hx, y: -hy, z: -hz },
      { x: hx, y: hy, z: -hz },   { x: -hx, y: hy, z: -hz },
      { x: -hx, y: -hy, z: hz },  { x: hx, y: -hy, z: hz },
      { x: hx, y: hy, z: hz },    { x: -hx, y: hy, z: hz }
    ];
    const verts = rawVerts.map(v => {
      const lv = matVec3(bone.m, { x: v.x + localCenter[0], y: v.y + localCenter[1], z: v.z + localCenter[2] });
      return {
        x: (bone.p.x + lv.x) * scale + worldOrigin.x,
        y: (bone.p.y + lv.y) * scale + worldOrigin.y,
        z: (bone.p.z + lv.z) * scale + worldOrigin.z
      };
    });
    const rawFaces = [
      { idx: [0, 1, 2, 3], axis: 'z', n: { x: 0, y: 0, z: -1 } },
      { idx: [5, 4, 7, 6], axis: 'z', n: { x: 0, y: 0, z: 1 } },
      { idx: [4, 0, 3, 7], axis: 'x', n: { x: -1, y: 0, z: 0 } },
      { idx: [1, 5, 6, 2], axis: 'x', n: { x: 1, y: 0, z: 0 } },
      { idx: [3, 2, 6, 7], axis: 'y', n: { x: 0, y: 1, z: 0 } },
      { idx: [4, 5, 1, 0], axis: 'y', n: { x: 0, y: -1, z: 0 } }
    ];
    const faces = rawFaces.map(f => ({ idx: f.idx, axis: f.axis, n: matVec3(bone.m, f.n) }));
    const box = { objId, verts, faces };
    if (isHead) box.isHead = true;
    return box;
  }

  // 7.5-head True Hierarchical Matrix Skeleton Mannequin (with Waist, Hands, Feet & Front Face Visor!)
  function buildHumanMannequin(obj, collectHandles = null) {
    const p = obj.pose || 'stand';
    const o = { x: obj.x, y: obj.y, z: obj.z };
    const ry = obj.rotY || 0;
    const sc = obj.scale || 1;
    const parts = [];
    const addBox = (bone, center, sz, isHead = false) => parts.push(buildBoneBox(obj.id, bone, center, sz, sc, o, isHead));
    const boneWorldPos = bone => ({
      x: bone.p.x * sc + o.x,
      y: bone.p.y * sc + o.y,
      z: bone.p.z * sc + o.z
    });

    const poses = LEGACY_POSE_PARAMS;
    const j = obj.joints || {};
    const [bTX, bLLX, bLLS, bLK, bRLX, bRLS, bRK, bLAX, bLAS, bLE, bRAX, bRAS, bRE, baseDy] = poses[p] || poses.stand;
    const dy = typeof obj.hipDropOverride === 'number' ? obj.hipDropOverride : baseDy;

    const tX = bTX + (j.torsoPitch || 0);
    const tZ = j.torsoRoll || 0;
    const tY = j.torsoYaw || 0;
    const lAX = bLAX + (j.lArmPitch ?? j.lArm ?? 0);
    const lAS = -(bLAS + (j.lArmSpread || 0));
    const lAT = j.lArmTwist || 0;
    const lE  = bLE + (j.lElbow || 0);
    const lES = -(j.lElbowSwing || 0);
    const rAX = bRAX + (j.rArmPitch ?? j.rArm ?? 0);
    const rAS = (bRAS + (j.rArmSpread || 0));
    const rAT = j.rArmTwist || 0;
    const rE  = bRE + (j.rElbow || 0);
    const rES = (j.rElbowSwing || 0);

    const lLX = bLLX + (j.lLegPitch ?? j.lLeg ?? 0);
    const lLS = -(bLLS + (j.lLegSpread || 0));
    const lLT = j.lLegTwist || 0;
    const lK  = bLK + (j.lKnee || 0);
    const lKS = -(j.lKneeSwing || 0);
    const rLX = bRLX + (j.rLegPitch ?? j.rLeg ?? 0);
    const rLS = (bRLS + (j.rLegSpread || 0));
    const rLT = j.rLegTwist || 0;
    const rK  = bRK + (j.rKnee || 0);
    const rKS = (j.rKneeSwing || 0);

    // 1. ROOT PELVIS
    const rootBone = { p: { x: 0, y: 0.02 + dy, z: 0 }, m: matEuler(obj.rotX || 0, ry, obj.rotZ || 0) };
    addBox(rootBone, [0, 0, 0], [0.34, 0.22, 0.21]);

    // 2. SPINE / WAIST -> CHEST (True parent-child so shoulders & head NEVER detach!)
    const waistBone = childBone(rootBone, [0, 0.11, 0], tX * 0.45, tY * 0.45, tZ * 0.45);
    addBox(waistBone, [0, 0.09, 0], [0.27, 0.18, 0.18]);

    const chestBone = childBone(waistBone, [0, 0.17, 0], tX * 0.55, tY * 0.55, tZ * 0.55);
    addBox(chestBone, [0, 0.19, 0], [0.42, 0.36, 0.23]);

    // 3. NECK -> HEAD + FRONT FACE VISOR (Makes looking direction 100% unmistakable!)
    const autoHeadPitch = p === 'lean' ? -28 : 0;
    const neckBone = childBone(chestBone, [0, 0.37, 0], (autoHeadPitch + (j.headPitch || 0)) * 0.3, (j.headYaw || 0) * 0.3, (j.headRoll || 0) * 0.3);
    addBox(neckBone, [0, 0.055, 0], [0.10, 0.11, 0.10]);

    const headBone = childBone(neckBone, [0, 0.11, 0], (autoHeadPitch + (j.headPitch || 0)) * 0.7, (j.headYaw || 0) * 0.7, (j.headRoll || 0) * 0.7);
    addBox(headBone, [0, 0.135, 0.01], [0.22, 0.27, 0.24], true);
    // Subtle front face visor bar on +Z face so you instantly read gaze & profile!
    addBox(headBone, [0, 0.145, 0.135], [0.16, 0.045, 0.025]);

    // 4. ARMS (Parented strictly to Chest -> UpperArm -> Forearm -> Hand!)
    const buildArm = (prefix, sideX, rx1, ry1, rz1, rx2, rz2) => {
      const upper = childBone(chestBone, [sideX, 0.32, 0], rx1, ry1, rz1);
      addBox(upper, [0, -0.17, 0], [0.11, 0.34, 0.11]);
      const lower = childBone(upper, [0, -0.34, 0], rx2, 0, rz2);
      addBox(lower, [0, -0.155, 0], [0.092, 0.31, 0.092]);
      const hand = childBone(lower, [0, -0.31, 0], 0, 0, 0);
      addBox(hand, [0, -0.065, 0.01], [0.072, 0.13, 0.052]);
      if (collectHandles) {
        collectHandles.push({ key: `${prefix}_root`, isBallSocket: true, world: boneWorldPos(upper) });
        collectHandles.push({ key: `${prefix}_mid`, isBallSocket: true, world: boneWorldPos(lower) });
        collectHandles.push({ key: `${prefix}_end`, world: boneWorldPos(hand) });
      }
    };
    buildArm('lArm', -0.26, lAX, lAT, lAS, lE, lES);
    buildArm('rArm',  0.26, rAX, rAT, rAS, rE, rES);

    // 5. LEGS (Parented strictly to Pelvis -> Thigh -> Calf -> Forward-Pointing Foot!)
    const buildLeg = (prefix, sideX, rx1, ry1, rz1, rx2, rz2) => {
      const thigh = childBone(rootBone, [sideX, -0.10, 0], rx1, ry1, rz1);
      addBox(thigh, [0, -0.225, 0], [0.15, 0.45, 0.15]);
      const calf = childBone(thigh, [0, -0.45, 0], rx2, 0, rz2);
      addBox(calf, [0, -0.22, 0], [0.118, 0.44, 0.118]);
      const foot = childBone(calf, [0, -0.44, 0], 0, 0, 0);
      addBox(foot, [0, -0.038, 0.065], [0.10, 0.076, 0.23]);
      if (collectHandles) {
        collectHandles.push({ key: `${prefix}_root`, isBallSocket: true, world: boneWorldPos(thigh) });
        collectHandles.push({ key: `${prefix}_mid`, isBallSocket: true, world: boneWorldPos(calf) });
        collectHandles.push({ key: `${prefix}_end`, world: boneWorldPos(foot) });
      }
    };
    buildLeg('lLeg', -0.115, lLX, lLT, lLS, lK, lKS);
    buildLeg('rLeg',  0.115, rLX, rLT, rLS, rK, rKS);

    if (collectHandles) {
      collectHandles.push({ key: 'torso', isBallSocket: true, world: boneWorldPos(waistBone) });
      collectHandles.push({ key: 'head', isBallSocket: true, world: boneWorldPos(headBone) });
    }

    return parts;
  }

  function buildHollowFrame(obj) {
    const sx = obj.sx || 2.0, sy = obj.sy || 2.6, sz = obj.sz || 0.25;
    const t = Math.min(obj.thickness || 0.18, sx * 0.35, sy * 0.35);
    const origin = { x: obj.x, y: obj.y, z: obj.z };
    const wRot = [obj.rotX || 0, obj.rotY || 0, obj.rotZ || 0], sc = obj.scale || 1;
    const innerH = Math.max(0.05, sy - 2 * t);
    return [
      buildOrientedBox(obj.id, [0, (sy - t) * 0.5, 0], [sx, t, sz], [0, 0, 0], origin, wRot, sc),
      buildOrientedBox(obj.id, [0, -(sy - t) * 0.5, 0], [sx, t, sz], [0, 0, 0], origin, wRot, sc),
      buildOrientedBox(obj.id, [-(sx - t) * 0.5, 0, 0], [t, innerH, sz], [0, 0, 0], origin, wRot, sc),
      buildOrientedBox(obj.id, [(sx - t) * 0.5, 0, 0], [t, innerH, sz], [0, 0, 0], origin, wRot, sc)
    ];
  }

  let LEGACY_SHORT_POSES = new Set((catalog.poses && catalog.poses.legacy || []).map(p => String(p.id).toLowerCase()));

  function resolvePosePreset(poseKey) {
    if (!poseKey || typeof poseKey !== 'string') return null;
    const raw = poseKey.trim();
    if (!raw) return null;
    const lower = raw.toLowerCase();
    const allPoses = [...POSE_LIBRARY, ...(state.customPoses || [])];
    const exact = allPoses.find(p => p.id.toLowerCase() === lower || p.name === raw);
    if (exact) return exact;
    if (LEGACY_SHORT_POSES.has(lower)) return null;
    const stripped = lower.startsWith('lib_') ? lower.slice(4) : lower;
    return allPoses.find(p => p.id.toLowerCase() === `lib_${stripped}`) || null;
  }

  function allocObjId(requested) {
    if (requested !== undefined) {
      if (typeof requested !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(requested)) throw new Error('非法的对象 id');
      if (state.sceneObjects.some(o => o.id === requested)) throw new Error('对象 id 重复：' + requested);
      return requested;
    }
    let cand;
    do { cand = `obj_${state.nextObjUid++}`; }
    while (state.sceneObjects.some(o => o.id === cand) || (state._reservedIds && state._reservedIds.has(cand)));
    return cand;
  }

  function updateNextUid() {
    let max = 0;
    state.sceneObjects.forEach(o => { const m = /^obj_(\d+)$/.exec(o.id || ''); if (m) max = Math.max(max, parseInt(m[1], 10)); });
    state.nextObjUid = Math.max(state.nextObjUid, max + 1, 1);
  }

  function createSceneObject(type, opts = {}) {
    if (type === 'frame') {
      const id = allocObjId(opts.id);
      return {
        id, type: 'frame',
        name: opts.name || `frame_${state.nextObjUid - 1}`,
        x: opts.x ?? 0, y: opts.y ?? 0, z: opts.z ?? 0,
        sx: opts.sx ?? 1.8, sy: opts.sy ?? 2.4, sz: opts.sz ?? 0.22,
        thickness: opts.thickness ?? 0.16,
        rotX: opts.rotX ?? 0,
        rotY: opts.rotY ?? 0,
        rotZ: opts.rotZ ?? 0,
        scale: opts.scale ?? 1.0
      };
    }
    const id = allocObjId(opts.id);
    if (type === 'human') {
      const hCm = opts.height_cm ?? Math.round((opts.scale ?? 1.0) * 170);
      let rawPose = opts.pose;
      if (typeof rawPose === 'string' && LEGACY_SHORT_POSES.has(rawPose.trim().toLowerCase())) rawPose = rawPose.trim().toLowerCase();
      const libPreset = resolvePosePreset(rawPose);
      const resolvedPose = libPreset ? 'stand' : (rawPose || 'stand');
      const resolvedPoseLabel = opts.poseLabel || (libPreset ? libPreset.name : undefined);
      const resolvedHipDrop = typeof opts.hipDropOverride === 'number'
        ? opts.hipDropOverride
        : (libPreset && typeof libPreset.hipDrop === 'number' ? libPreset.hipDrop : undefined);
      const resolvedJoints = {
        ...defaultJoints(),
        ...(libPreset && libPreset.j ? libPreset.j : {}),
        ...(opts.joints || {})
      };
      return {
        id, type: 'human',
        name: opts.name || `char_${state.nextObjUid - 1}`,
        x: opts.x ?? 0, y: opts.y ?? 0, z: opts.z ?? 0,
        sx: 0.6, sy: 2.1, sz: 0.4,
        rotX: opts.rotX ?? 0,
        rotY: opts.rotY ?? 140,
        rotZ: opts.rotZ ?? 0,
        height_cm: hCm,
        scale: hCm / 170,
        pose: resolvedPose,
        ...(resolvedPoseLabel ? { poseLabel: resolvedPoseLabel } : {}),
        ...(typeof resolvedHipDrop === 'number' ? { hipDropOverride: resolvedHipDrop } : {}),
        joints: resolvedJoints
      };
    }
    if (type === 'plane') {
      return {
        id, type: 'plane',
        name: opts.name || `plane_${state.nextObjUid - 1}`,
        x: opts.x ?? 0, y: opts.y ?? -1.41, z: opts.z ?? 0,
        sx: opts.sx ?? 3.2, sy: opts.sy ?? 0.08, sz: opts.sz ?? 3.2,
        rotX: opts.rotX ?? 0,
        rotY: opts.rotY ?? 0,
        rotZ: opts.rotZ ?? 0,
        scale: opts.scale ?? 1.0
      };
    }
    return {
      id, type: 'box',
      name: opts.name || `box_${state.nextObjUid - 1}`,
      x: opts.x ?? 0, y: opts.y ?? 0, z: opts.z ?? 0,
      sx: opts.sx ?? 1.15, sy: opts.sy ?? 1.15, sz: opts.sz ?? 1.15,
      rotX: opts.rotX ?? 0,
      rotY: opts.rotY ?? 0,
      rotZ: opts.rotZ ?? 0,
      scale: opts.scale ?? 1.0
    };
  }

  function loadScenePreset(preset) {
    const defs = (catalog.scenes && (catalog.scenes.items || catalog.scenes.scenes)) || [];
    const def = defs.find(s => s.id === preset) || defs.find(s => s.id === 'nine');
    state.scenePreset = def ? def.id : preset;
    state.sceneObjects = [];
    state.selectedObjectId = null;
    state.selectedObjectIds = [];
    state.nextObjUid = 1;
    state.sceneUndoStack = [];
    state.sceneRedoStack = [];
    if (!def) return;
    const reserved = new Set((def.objects || []).map(o => o.id).filter(Boolean));
    state._reservedIds = reserved;
    (def.objects || []).forEach(o => { state.sceneObjects.push(createSceneObject(o.type || 'box', o)); });
    state._reservedIds = null;
    if (def.snapAllGround) state.sceneObjects.forEach(o => snapObjectToGround(o));
    if (typeof def.selectedIndex === 'number' && state.sceneObjects[def.selectedIndex]) {
      state.selectedObjectId = state.sceneObjects[def.selectedIndex].id;
      state.selectedObjectIds = [state.selectedObjectId];
    }
    updateNextUid();
  }

  function getObjectWorldYBounds(obj) {
    const parts = obj.type === 'human'
      ? buildHumanMannequin(obj)
      : (obj.type === 'frame'
        ? buildHollowFrame(obj)
        : [buildOrientedBox(obj.id, [0, 0, 0], [obj.sx, obj.sy, obj.sz], [0, 0, 0], { x: obj.x, y: obj.y, z: obj.z }, [obj.rotX || 0, obj.rotY || 0, obj.rotZ || 0], obj.scale || 1)]);
    let minY = Infinity, maxY = -Infinity;
    parts.forEach(p => p.verts.forEach(v => {
      if (v.y < minY) minY = v.y;
      if (v.y > maxY) maxY = v.y;
    }));
    return { minY, maxY };
  }

  function snapObjectToGround(obj) {
    if (!obj) return;
    const { minY } = getObjectWorldYBounds(obj);
    if (Number.isFinite(minY)) obj.y = Number((obj.y + (GROUND_Y - minY)).toFixed(3));
  }

  function snapSelectedOntoBase() {
    const selected = state.selectedObjectIds
      .map(id => state.sceneObjects.find(o => o.id === id))
      .filter(Boolean);
    if (selected.length < 2) {
      showToast('请先按住 Shift 多选至少 2 个物体（例如底下的立方体/平面 + 上面的人偶）');
      return;
    }
    pushSceneUndo();
    const surfaces = selected.filter(o => o.type !== 'human');
    const pool = surfaces.length ? surfaces : selected;
    let baseObj = pool[0];
    let baseMin = getObjectWorldYBounds(baseObj).minY;
    pool.forEach(o => {
      const m = getObjectWorldYBounds(o).minY;
      if (m < baseMin) { baseMin = m; baseObj = o; }
    });

    const baseTopY = getObjectWorldYBounds(baseObj).maxY;
    const baseHalfX = (baseObj.sx || 1) * (baseObj.scale || 1) * 0.5;
    const baseHalfZ = (baseObj.sz || 1) * (baseObj.scale || 1) * 0.5;

    const uppers = selected.filter(o => o.id !== baseObj.id);
    let curTopY = baseTopY;
    uppers.forEach(u => {
      if (Math.abs(u.x - baseObj.x) > baseHalfX * 1.15 || Math.abs(u.z - baseObj.z) > baseHalfZ * 1.15) {
        u.x = baseObj.x;
        u.z = baseObj.z;
      }
      const ub = getObjectWorldYBounds(u);
      if (Number.isFinite(ub.minY)) {
        u.y = Number((u.y + (curTopY - ub.minY)).toFixed(3));
        curTopY = getObjectWorldYBounds(u).maxY;
      }
    });
    syncSceneObjectUI();
    requestRender();
    showToast(`已将 ${uppers.map(u => u.name).join('、')} 精准吸附到 ${baseObj.name} 顶面！`);
  }

  function getSceneBoxes() {
    const boxes = [];
    state.sceneObjects.forEach(obj => {
      if (obj.type === 'human') {
        boxes.push(...buildHumanMannequin(obj));
      } else if (obj.type === 'frame') {
        boxes.push(...buildHollowFrame(obj));
      } else {
        boxes.push(buildOrientedBox(
          obj.id, [0, 0, 0], [obj.sx, obj.sy, obj.sz], [0, 0, 0],
          { x: obj.x, y: obj.y, z: obj.z }, [obj.rotX || 0, obj.rotY || 0, obj.rotZ || 0], obj.scale || 1
        ));
      }
    });
    return boxes;
  }

  // =========================================================================
  // 5. CORE RENDERER (Supports both Live Canvas & High-Res Export Canvas)
  // =========================================================================

  function renderToContext(g, width, height, opts = {}) {
    const renderMode = opts.renderMode || 'standard'; // 'standard' | 'depth' | 'lineart' | 'normal'
    const isAI = renderMode !== 'standard';
    const showBg = opts.transparent ? false : true;
    const showGrid = isAI ? false : (opts.grid !== undefined ? opts.grid : true);
    const showFov = isAI ? false : (opts.fov !== undefined ? opts.fov : state.show.fovRings);
    const showCubes = opts.cubes !== undefined ? opts.cubes : state.show.cubes;
    const showStrokes = renderMode === 'depth' || renderMode === 'normal' ? false : (opts.strokes !== undefined ? opts.strokes : true);
    const isExport = !!opts.isExport;

    g.clearRect(0, 0, width, height);
    if (showBg) {
      if (renderMode === 'depth') g.fillStyle = '#000000';
      else if (renderMode === 'lineart') g.fillStyle = '#ffffff';
      else if (renderMode === 'normal') g.fillStyle = '#8080ff';
      else g.fillStyle = state.paperBg;
      g.fillRect(0, 0, width, height);
    }

    const frame = getActiveFrameRect(width, height, isExport);
    const cx0 = frame.fx + frame.fw * 0.5;
    const cy0 = frame.fy + frame.fh * 0.5;
    const scale = getScaleFactor(frame.fw, frame.fh);
    const basis = getCameraBasis(state.yaw, state.pitch, state.roll);
    const lineScale = isExport ? Math.max(1, width / 1200) : 1;

    // 0. Reference Image Overlay
    if (state.refImg && !isExport) {
      g.save();
      g.globalAlpha = state.refOpacity;
      const imgAspect = state.refImg.width / state.refImg.height;
      const canAspect = width / height;
      let dw = width, dh = height;
      if (imgAspect > canAspect) { dh = width / imgAspect; } else { dw = height * imgAspect; }
      g.drawImage(state.refImg, cx0 - dw / 2, cy0 - dh / 2, dw, dh);
      g.restore();
    }

    // Helper to draw a projected great-circle curve
    const drawGreatCircle = (uVec, vVec, color, lineWidth, alpha, dash = []) => {
      g.save();
      g.strokeStyle = color;
      g.lineWidth = lineWidth * lineScale;
      g.globalAlpha = alpha;
      if (dash.length) g.setLineDash(dash.map(d => d * lineScale));
      g.beginPath();
      let prev = null;
      const maxJump = Math.min(width, height) * 0.25;
      for (let i = 0; i <= UNIT_CIRCLE_STEPS; i++) {
        const ca = UNIT_CIRCLE_COS[i], sa = UNIT_CIRCLE_SIN[i];
        const wx = uVec.x * ca + vVec.x * sa;
        const wy = uVec.y * ca + vVec.y * sa;
        const wz = uVec.z * ca + vVec.z * sa;
        const pt = projectWorldDirToScreen(wx, wy, wz, basis, cx0, cy0, scale);
        if (!pt || Math.abs(pt.x - cx0) > width * 2.5 || Math.abs(pt.y - cy0) > height * 2.5) {
          prev = null;
          continue;
        }
        if (prev && prev.hemi === pt.hemi && Math.hypot(pt.x - prev.x, pt.y - prev.y) < maxJump) {
          g.lineTo(pt.x, pt.y);
        } else {
          g.moveTo(pt.x, pt.y);
        }
        prev = pt;
      }
      g.stroke();
      g.restore();
    };

    // 1. PERSPECTIVE GRID LINES (Great circles passing through X, Y, Z vanishing points)
    if (showGrid) {
      const pA = PROJ_MAP[state.projA];
      if (pA.isParallel && !state.blendEnabled) {
        drawParallelGrid(g, width, height, basis, cx0, cy0, scale, lineScale);
      } else {
        const N = state.gridDensity;
        const alpha = state.gridOpacity;
        const lw = state.gridWidth;

        // X-axis vanishing lines (pass through (+1,0,0) and (-1,0,0))
        if (state.show.x) {
          for (let i = 0; i < N; i++) {
            const ang = (i / N) * Math.PI;
            const isMain = (i === 0 || i === N / 2);
            drawGreatCircle(
              { x: 1, y: 0, z: 0 },
              { x: 0, y: Math.cos(ang), z: Math.sin(ang) },
              state.colors.x,
              isMain ? lw * 1.6 : lw,
              isMain ? Math.min(1, alpha * 1.8) : alpha
            );
          }
        }

        // Y-axis vanishing lines (vertical lines passing through Zenith/Nadir (0,±1,0))
        if (state.show.y) {
          for (let i = 0; i < N; i++) {
            const ang = (i / N) * Math.PI;
            const isMain = (i === 0 || i === N / 2);
            drawGreatCircle(
              { x: 0, y: 1, z: 0 },
              { x: Math.cos(ang), y: 0, z: Math.sin(ang) },
              state.colors.y,
              isMain ? lw * 1.6 : lw,
              isMain ? Math.min(1, alpha * 1.8) : alpha
            );
          }
        }

        // Z-axis vanishing lines (depth lines passing through (0,0,±1))
        if (state.show.z) {
          for (let i = 0; i < N; i++) {
            const ang = (i / N) * Math.PI;
            const isMain = (i === 0 || i === N / 2);
            drawGreatCircle(
              { x: 0, y: 0, z: 1 },
              { x: Math.cos(ang), y: Math.sin(ang), z: 0 },
              state.colors.z,
              isMain ? lw * 1.6 : lw,
              isMain ? Math.min(1, alpha * 1.8) : alpha
            );
          }
        }

        // 45° Diagonal Measuring Lines
        if (state.show.diag) {
          const s2 = Math.SQRT1_2;
          for (let i = 0; i < Math.max(4, N / 2); i++) {
            const ang = (i / Math.max(4, N / 2)) * Math.PI;
            drawGreatCircle(
              { x: s2, y: 0, z: s2 },
              { x: -s2 * Math.sin(ang), y: Math.cos(ang), z: s2 * Math.sin(ang) },
              state.colors.diag, lw * 0.9, alpha * 0.8, [4, 4]
            );
          }
        }

        // Horizon Line (World Y = 0 plane)
        if (state.show.horizon) {
          drawGreatCircle(
            { x: 1, y: 0, z: 0 },
            { x: 0, y: 0, z: 1 },
            state.colors.horizon,
            lw * 2.0,
            0.9
          );
          // Label "视平线"
          const hp = projectWorldDirToScreen(basis.right.x, 0, basis.right.z, basis, cx0, cy0, scale);
          if (hp && hp.x > 20 && hp.x < width - 50 && hp.y > 20 && hp.y < height - 20) {
            drawPillLabel(g, Math.min(width - 42, Math.max(42, cx0 + Math.min(width, height) * 0.42)), hp.y, '视平线', state.colors.horizon, lineScale);
          }
        }
      }
    }

    // 2. FOV REFERENCE RINGS (FOV 60° / 90° / 180° / 270° / 360° like in video!)
    if (showFov && (!PROJ_MAP[state.projA].isParallel || state.blendEnabled)) {
      const rings = [
        { deg: 90, color: state.colors.x },
        { deg: 180, color: state.colors.y },
        { deg: 270, color: state.colors.z },
        { deg: 360, color: state.colors.fov }
      ];
      rings.forEach(ring => {
        if (ring.deg > state.fov + 45) return;
        const halfRad = (ring.deg * 0.5) * DEG;
        const s = Math.sin(halfRad), c = Math.cos(halfRad);
        const steps = 96;
        g.save();
        g.strokeStyle = ring.color;
        g.lineWidth = 1.4 * lineScale;
        g.globalAlpha = 0.72;
        g.beginPath();
        let prev = null;
        let labelPt = null;
        const maxJump = Math.min(width, height) * 0.25;
        for (let i = 0; i <= steps; i++) {
          const a = (i / steps) * Math.PI * 2;
          const p = projectCamDir(s * Math.cos(a), s * Math.sin(a), c);
          if (!p || !Number.isFinite(p.u) || !Number.isFinite(p.v)) { prev = null; continue; }
          const sx = cx0 + p.u * scale, sy = cy0 - p.v * scale;
          if (Math.abs(sx - cx0) > width * 2 || Math.abs(sy - cy0) > height * 2) { prev = null; continue; }
          if (i === 12) labelPt = { x: sx, y: sy };
          if (prev && prev.hemi === p.hemi && Math.hypot(sx - prev.x, sy - prev.y) < maxJump) {
            g.lineTo(sx, sy);
          } else {
            g.moveTo(sx, sy);
          }
          prev = { x: sx, y: sy, hemi: p.hemi };
        }
        g.stroke();
        g.restore();

        if (labelPt && labelPt.x > 25 && labelPt.x < width - 25 && labelPt.y > 20 && labelPt.y < height - 20) {
          drawPillLabel(g, labelPt.x, labelPt.y, `FOV ${ring.deg}°`, ring.color, lineScale);
        }
      });
    }

    // 3. VANISHING POINT MARKERS
    if (showGrid && state.show.vp && (!PROJ_MAP[state.projA].isParallel || state.blendEnabled)) {
      const vps = [
        { dir: [1, 0, 0], label: '+X', color: state.colors.x },
        { dir: [-1, 0, 0], label: '-X', color: state.colors.x },
        { dir: [0, 1, 0], label: '+Y 天顶', color: state.colors.y },
        { dir: [0, -1, 0], label: '-Y 天底', color: state.colors.y },
        { dir: [0, 0, 1], label: '+Z 中心', color: state.colors.z },
        { dir: [0, 0, -1], label: '-Z 后方', color: state.colors.z }
      ];
      vps.forEach(vp => {
        const pt = projectWorldDirToScreen(vp.dir[0], vp.dir[1], vp.dir[2], basis, cx0, cy0, scale);
        if (!pt || pt.x < 10 || pt.x > width - 10 || pt.y < 10 || pt.y > height - 10) return;
        g.save();
        g.fillStyle = vp.color;
        g.beginPath();
        g.arc(pt.x, pt.y, 4 * lineScale, 0, Math.PI * 2);
        g.fill();
        g.strokeStyle = state.isDark ? '#0f172a' : '#ffffff';
        g.lineWidth = 1.5 * lineScale;
        g.stroke();
        g.font = `600 ${10 * lineScale}px Inter, sans-serif`;
        g.fillStyle = vp.color;
        g.fillText(vp.label, pt.x + 7 * lineScale, pt.y + 3 * lineScale);
        g.restore();
      });
    }

    // 4. 3D WORKING PLANE GRID (When in 3D Canvas Mode)
    if (state.canvasMode === '3d') {
      draw3DWorkingPlane(g, width, height, basis, cx0, cy0, scale, lineScale);
    }

    // 4.2. REFERENCE GROUND PLANE GRID (Y = GROUND_Y)
    if (!isAI && state.show.groundGrid && state.canvasMode !== '3d') {
      drawReferenceGroundPlane(g, width, height, basis, cx0, cy0, scale, lineScale);
    }

    // 4.5. 2D LAYOUT OVERLAY BOXES — BEHIND 3D LAYER (Normalized to active MOSS frame!)
    if (!isAI) {
      drawLayout2DBoxes(g, frame, 'behind', lineScale);
    }

    // 5. 3D REFERENCE CUBES / SCENE
    if (showCubes) {
      draw3DScene(g, width, height, basis, cx0, cy0, scale, lineScale, isExport, renderMode);
    }

    // 5.5. 2D LAYOUT OVERLAY BOXES — FRONT LAYER
    if (!isAI) {
      drawLayout2DBoxes(g, frame, 'front', lineScale);
    }

    // 6. USER HAND-DRAWN STROKES (Re-projected live in ANY perspective!)
    if (showStrokes) {
      drawAllStrokes(g, width, height, basis, cx0, cy0, scale, lineScale);
    }

    // 6.5. MOSS BBOX & HEAD SAFE-BOX OVERLAY
    if ((opts.bboxOverlay || (!isExport && state.showBboxOverlay)) && !isAI) {
      drawMossBboxOverlay(g, frame, lineScale, opts.precompiled || null);
    }

    // 6.8. BLENDER-STYLE OBJECT GIZMO (Object Mode) vs BALL-JOINT SKELETON (Pose Mode)
    const selObj = state.sceneObjects.find(o => o.id === state.selectedObjectId);
    if (!isExport && !isAI && selObj && state.poseStudioOpen && selObj.type === 'human') {
      lastGizmoGeometry = null;
      drawMannequinJointHandles(g, basis, cx0, cy0, scale);
    } else if (!isExport && !isAI && selObj && state.tool === 'select') {
      lastJointHandles = [];
      drawTransformGizmo(g, selObj, width, height, basis, cx0, cy0, scale);
    } else if (!isExport) {
      lastJointHandles = [];
      lastGizmoGeometry = null;
    }

    // 6.9. BLENDER TOP-RIGHT 3D ORIENTATION COMPASS
    if (!isExport && !isAI) {
      drawViewAxisCompass(g, width, height, basis);
    }

    // 7. COMPOSITION GUIDES (Crop Frame, Rule of Thirds, Center Crosshair)
    if (!isExport) {
      drawCompositionGuides(g, width, height, cx0, cy0);
    } else if (showFov) {
      // Subtle export info badge
      const pName = state.blendEnabled
        ? `${PROJ_MAP[state.projA].name} ↔ ${PROJ_MAP[state.projB].name} (${Math.round(state.blendWeight * 100)}%)`
        : PROJ_MAP[state.projA].name;
      g.save();
      g.font = `600 ${13 * lineScale}px Inter, sans-serif`;
      g.fillStyle = state.isDark ? 'rgba(226,232,240,0.75)' : 'rgba(30,41,59,0.7)';
      g.fillText(`Frustum · ${pName} · FOV ${state.fov}°`, 18 * lineScale, height - 18 * lineScale);
      g.restore();
    }
  }

  function drawPillLabel(g, x, y, text, color, lineScale) {
    g.save();
    g.font = `600 ${10 * lineScale}px Inter, sans-serif`;
    const tw = g.measureText(text).width;
    const pw = tw + 12 * lineScale;
    const ph = 16 * lineScale;
    g.fillStyle = state.isDark ? 'rgba(15,23,42,0.88)' : 'rgba(255,255,255,0.9)';
    g.strokeStyle = color;
    g.lineWidth = 1.1 * lineScale;
    g.beginPath();
    g.roundRect(x - pw / 2, y - ph / 2, pw, ph, ph / 2);
    g.fill();
    g.stroke();
    g.fillStyle = color;
    g.textAlign = 'center';
    g.textBaseline = 'middle';
    g.fillText(text, x, y + 0.5 * lineScale);
    g.restore();
  }

  function drawParallelGrid(g, width, height, basis, cx0, cy0, scale, lineScale) {
    const drawAxisLines = (dir, ortho1, color, active) => {
      if (!active) return;
      g.save();
      g.strokeStyle = color;
      g.lineWidth = state.gridWidth * lineScale;
      g.globalAlpha = state.gridOpacity;
      const count = state.gridDensity;
      for (let i = -count; i <= count; i++) {
        const p1 = projectWorldPointToScreen(
          { x: ortho1.x * i * 1.1 - dir.x * 18, y: ortho1.y * i * 1.1 - dir.y * 18, z: ortho1.z * i * 1.1 - dir.z * 18 },
          basis, cx0, cy0, scale
        );
        const p2 = projectWorldPointToScreen(
          { x: ortho1.x * i * 1.1 + dir.x * 18, y: ortho1.y * i * 1.1 + dir.y * 18, z: ortho1.z * i * 1.1 + dir.z * 18 },
          basis, cx0, cy0, scale
        );
        if (!p1 || !p2) continue;
        g.beginPath();
        g.moveTo(p1.x, p1.y);
        g.lineTo(p2.x, p2.y);
        g.stroke();
      }
      g.restore();
    };
    drawAxisLines({ x: 1, y: 0, z: 0 }, { x: 0, y: 0, z: 1 }, state.colors.x, state.show.x);
    drawAxisLines({ x: 0, y: 1, z: 0 }, { x: 1, y: 0, z: 0 }, state.colors.y, state.show.y);
    drawAxisLines({ x: 0, y: 0, z: 1 }, { x: 1, y: 0, z: 0 }, state.colors.z, state.show.z);
  }

  function drawReferenceGroundPlane(g, width, height, basis, cx0, cy0, scale, lineScale) {
    const camPos = getCameraPosition(basis);
    const maxJump = Math.min(width, height) * 0.25;
    const range = 9;
    g.save();
    for (let i = -range; i <= range; i++) {
      const isCenter = i === 0;
      const isLane = Math.abs(i) === 2;
      for (let dir = 0; dir < 2; dir++) {
        g.strokeStyle = isCenter
          ? (state.isDark ? 'rgba(148,163,184,0.45)' : 'rgba(100,116,139,0.45)')
          : (isLane && dir === 0 ? 'rgba(245,158,11,0.38)' : (state.isDark ? 'rgba(148,163,184,0.18)' : 'rgba(100,116,139,0.20)'));
        g.lineWidth = (isCenter ? 1.3 : 0.85) * lineScale;
        g.setLineDash(isLane && dir === 0 ? [6 * lineScale, 6 * lineScale] : []);
        g.beginPath();
        let prev = null;
        for (let s = -range; s <= range; s += 0.5) {
          const p3 = dir === 0 ? { x: i, y: GROUND_Y, z: s } : { x: s, y: GROUND_Y, z: i };
          const p2 = projectWorldPointToScreen(p3, basis, cx0, cy0, scale, camPos);
          if (!p2 || Math.abs(p2.x - cx0) > width * 2.2 || Math.abs(p2.y - cy0) > height * 2.2) { prev = null; continue; }
          if (prev && prev.hemi === p2.hemi && Math.hypot(p2.x - prev.x, p2.y - prev.y) < maxJump) g.lineTo(p2.x, p2.y);
          else g.moveTo(p2.x, p2.y);
          prev = p2;
        }
        g.stroke();
      }
    }
    g.restore();
  }

  function draw3DWorkingPlane(g, width, height, basis, cx0, cy0, scale, lineScale) {
    const plane = state.activePlane;
    const off = state.planeOffset;
    const color = plane === 'xz' ? '#3b82f6' : (plane === 'xy' ? '#ef4444' : '#10b981');
    const makePt = (a, b) => plane === 'xz' ? { x: a, y: off, z: b } : (plane === 'xy' ? { x: a, y: b, z: off } : { x: off, y: b, z: a });

    // Translucent center working quad (like video 02:11-02:35)
    const quad = [makePt(-1.5, -1.5), makePt(1.5, -1.5), makePt(1.5, 1.5), makePt(-1.5, 1.5)]
      .map(p => projectWorldPointToScreen(p, basis, cx0, cy0, scale));
    if (quad.every(Boolean)) {
      g.save();
      g.fillStyle = color;
      g.globalAlpha = 0.14;
      g.beginPath();
      g.moveTo(quad[0].x, quad[0].y);
      for (let i = 1; i < 4; i++) g.lineTo(quad[i].x, quad[i].y);
      g.closePath();
      g.fill();
      g.globalAlpha = 0.65;
      g.strokeStyle = color;
      g.lineWidth = 1.5 * lineScale;
      g.stroke();
      g.restore();
    }

    // Plane grid lines
    g.save();
    g.strokeStyle = color;
    g.lineWidth = 0.9 * lineScale;
    g.globalAlpha = 0.28;
    const range = 5;
    for (let i = -range; i <= range; i++) {
      for (let dir = 0; dir < 2; dir++) {
        g.beginPath();
        let prev = null;
        for (let s = -range; s <= range; s += 0.5) {
          const p3 = dir === 0 ? makePt(i, s) : makePt(s, i);
          const p2 = projectWorldPointToScreen(p3, basis, cx0, cy0, scale);
          if (!p2) { prev = null; continue; }
          if (prev && Math.hypot(p2.x - prev.x, p2.y - prev.y) < width * 0.4) g.lineTo(p2.x, p2.y);
          else g.moveTo(p2.x, p2.y);
          prev = p2;
        }
        g.stroke();
      }
    }
    g.restore();
  }

  const RECTILINEAR_PROJS = new Set(['rect_1pt', 'rect_2pt', 'rect_3pt', 'pincushion']);

  function clipPolygonNearPlane(pts3, basis, camPos, zNear = 0.12) {
    const camPts = pts3.map(p => ({
      w: p,
      c: worldToCam({ x: p.x - camPos.x, y: p.y - camPos.y, z: p.z - camPos.z }, basis)
    }));
    const out = [];
    for (let i = 0; i < camPts.length; i++) {
      const cur = camPts[i];
      const nxt = camPts[(i + 1) % camPts.length];
      const curIn = cur.c.z >= zNear;
      const nxtIn = nxt.c.z >= zNear;
      if (curIn) out.push(cur.w);
      if (curIn !== nxtIn) {
        const t = (zNear - cur.c.z) / (nxt.c.z - cur.c.z);
        out.push({
          x: cur.w.x + (nxt.w.x - cur.w.x) * t,
          y: cur.w.y + (nxt.w.y - cur.w.y) * t,
          z: cur.w.z + (nxt.w.z - cur.w.z) * t
        });
      }
    }
    return out;
  }

  let lastRenderedFaces = [];

  function draw3DScene(g, width, height, basis, cx0, cy0, scale, lineScale, isExport = false, renderMode = 'standard') {
    const boxes = getSceneBoxes();
    const camPos = getCameraPosition(basis);
    const isParallel = PROJ_MAP[state.projA].isParallel && !state.blendEnabled;
    const useNearClip = !isParallel && !state.blendEnabled && RECTILINEAR_PROJS.has(state.projA);
    const drawFaces = [];

    boxes.forEach(box => {
      box.faces.forEach(face => {
        const pts3 = face.idx.map(i => box.verts[i]);
        const center = {
          x: (pts3[0].x + pts3[2].x) * 0.5,
          y: (pts3[0].y + pts3[2].y) * 0.5,
          z: (pts3[0].z + pts3[2].z) * 0.5
        };
        // Backface check
        const viewVec = isParallel
          ? { x: -basis.fwd.x, y: -basis.fwd.y, z: -basis.fwd.z }
          : { x: camPos.x - center.x, y: camPos.y - center.y, z: camPos.z - center.z };
        const dot = viewVec.x * face.n.x + viewVec.y * face.n.y + viewVec.z * face.n.z;
        if (state.show.cubeSolid && dot <= 0) return;

        // Clip polygon against camera near plane in rectilinear projections so close-up/foreground props never vanish!
        const facePts = useNearClip ? clipPolygonNearPlane(pts3, basis, camPos, 0.12) : pts3;
        if (facePts.length < 3) return;

        // Subdivide each edge so curves bend smoothly in fisheye/cylindrical projections!
        const poly = [];
        const segs = useNearClip ? 2 : 6;
        let ok = true;
        let hemiRef = undefined;
        for (let e = 0; e < facePts.length; e++) {
          const a = facePts[e], b = facePts[(e + 1) % facePts.length];
          for (let s = 0; s < segs; s++) {
            const t = s / segs;
            const p = projectWorldPointToScreen(
              { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t, z: a.z + (b.z - a.z) * t },
              basis, cx0, cy0, scale, camPos
            );
            if (!p) { ok = false; break; }
            if (hemiRef === undefined) hemiRef = p.hemi;
            else if (p.hemi !== hemiRef) { ok = false; break; }
            poly.push(p);
          }
          if (!ok) break;
        }
        if (!ok || poly.length < 3) return;
        const depth = isParallel
          ? worldToCam(center, basis).z
          : Math.hypot(center.x - camPos.x, center.y - camPos.y, center.z - camPos.z);
        drawFaces.push({ objId: box.objId, poly, axis: face.axis, depth });
      });
    });

    // Painter's algorithm sort (far to near)
    drawFaces.sort((a, b) => b.depth - a.depth);
    if (!isExport) lastRenderedFaces = drawFaces;

    // Dynamic Key-Light Ground Shadows (cast opposite to Key Light clock & elevation!)
    if (renderMode === 'standard' && state.show.shadow) {
      const groundY = -1.45;
      const worldLightAng = (state.yaw + state.lightClockDeg) * DEG;
      const stretch = clamp(0.8 / Math.tan(Math.max(10, state.lightElevDeg) * DEG), 0.15, 2.2);
      const sxOff = -Math.sin(worldLightAng) * stretch * 0.55;
      const szOff = -Math.cos(worldLightAng) * stretch * 0.55;
      g.save();
      state.sceneObjects.forEach(obj => {
        const rad = obj.type === 'human' ? 0.44 * (obj.scale || 1) : Math.max(obj.sx, obj.sz) * 0.55 * (obj.scale || 1);
        const pts = [];
        for (let i = 0; i < 16; i++) {
          const a = (i / 16) * Math.PI * 2;
          const p = projectWorldPointToScreen(
            { x: obj.x + sxOff + Math.cos(a) * rad, y: groundY, z: obj.z + szOff + Math.sin(a) * rad },
            basis, cx0, cy0, scale
          );
          if (p) pts.push(p);
        }
        if (pts.length >= 6) {
          g.beginPath();
          g.moveTo(pts[0].x, pts[0].y);
          for (let i = 1; i < pts.length; i++) g.lineTo(pts[i].x, pts[i].y);
          g.closePath();
          g.fillStyle = state.isDark ? 'rgba(0,0,0,0.48)' : 'rgba(15,23,42,0.18)';
          g.fill();
        }
      });
      g.restore();
    }

    // Compute min/max depth for smooth AI Depth Map normalization
    let minD = Infinity, maxD = -Infinity;
    if (renderMode === 'depth') {
      drawFaces.forEach(f => { if (f.depth < minD) minD = f.depth; if (f.depth > maxD) maxD = f.depth; });
      if (!Number.isFinite(minD) || maxD - minD < 0.5) { minD = 1; maxD = 12; }
    }

    const faceColors = {
      z: 'rgba(239, 68, 68, 0.65)',   // Red front/back
      x: 'rgba(16, 185, 129, 0.65)',  // Green sides
      y: 'rgba(59, 130, 246, 0.65)'   // Blue top/bottom
    };
    const normalColors = {
      z: '#8080ff', // Front normal (blue-violet)
      x: '#ff8080', // Side normal (red-pink)
      y: '#80ff80'  // Top normal (green)
    };

    g.save();
    drawFaces.forEach(f => {
      const isPrimarySel = !isExport && f.objId && f.objId === state.selectedObjectId;
      const isMultiSel = !isExport && f.objId && state.selectedObjectIds.includes(f.objId);
      const isSel = isPrimarySel || isMultiSel;
      g.beginPath();
      g.moveTo(f.poly[0].x, f.poly[0].y);
      for (let i = 1; i < f.poly.length; i++) g.lineTo(f.poly[i].x, f.poly[i].y);
      g.closePath();

      if (renderMode === 'depth') {
        const norm = 1 - clamp((f.depth - minD) / (maxD - minD + 1.5), 0, 1);
        const lum = Math.round(45 + norm * 210);
        g.globalAlpha = 1;
        g.fillStyle = `rgb(${lum},${lum},${lum})`;
        g.fill();
        g.strokeStyle = `rgb(${lum},${lum},${lum})`;
        g.lineWidth = 0.6 * lineScale;
        g.stroke();
      } else if (renderMode === 'lineart') {
        g.globalAlpha = 1;
        g.fillStyle = '#ffffff';
        g.fill();
        g.strokeStyle = '#0f172a';
        g.lineWidth = 1.6 * lineScale;
        g.stroke();
      } else if (renderMode === 'normal') {
        g.globalAlpha = 1;
        g.fillStyle = normalColors[f.axis];
        g.fill();
      } else {
        if (state.show.cubeSolid) {
          g.globalAlpha = isSel ? Math.min(1, state.cubeOpacity + 0.18) : state.cubeOpacity;
          g.fillStyle = faceColors[f.axis];
          g.fill();
        }
        g.globalAlpha = isSel ? 1 : Math.min(1, state.cubeOpacity + 0.25);
        g.strokeStyle = isPrimarySel ? '#f59e0b' : (isMultiSel ? '#38bdf8' : (state.isDark ? '#e2e8f0' : '#1e293b'));
        g.lineWidth = (isSel ? 2.0 : 1.15) * lineScale;
        g.stroke();
      }
    });
    g.restore();
  }

  function drawAllStrokes(g, width, height, basis, cx0, cy0, scale, lineScale) {
    const maxJump = Math.min(width, height) * 0.25;

    // Sphere strokes (from 2D Sphere Perspective Canvas)
    state.sphereStrokes.forEach(st => {
      if (st.points.length < 2) return;
      g.save();
      g.strokeStyle = st.color;
      g.lineWidth = st.width * lineScale;
      g.lineCap = 'round';
      g.lineJoin = 'round';
      g.beginPath();
      let prev = null;
      for (let i = 0; i < st.points.length; i++) {
        const pt = st.points[i];
        const s = projectWorldDirToScreen(pt.x, pt.y, pt.z, basis, cx0, cy0, scale);
        if (!s) { prev = null; continue; }
        if (prev && prev.hemi === s.hemi && Math.hypot(s.x - prev.x, s.y - prev.y) < maxJump) {
          g.lineTo(s.x, s.y);
        } else {
          g.moveTo(s.x, s.y);
        }
        prev = s;
      }
      g.stroke();
      g.restore();
    });

    // 3D Spatial Strokes (from 3D Working Plane Canvas)
    state.strokes3D.forEach(st => {
      if (st.points.length < 2) return;
      g.save();
      g.strokeStyle = st.color;
      g.lineWidth = st.width * lineScale;
      g.lineCap = 'round';
      g.lineJoin = 'round';
      g.beginPath();
      let prev = null;
      for (let i = 0; i < st.points.length; i++) {
        const s = projectWorldPointToScreen(st.points[i], basis, cx0, cy0, scale);
        if (!s) { prev = null; continue; }
        if (prev && prev.hemi === s.hemi && Math.hypot(s.x - prev.x, s.y - prev.y) < maxJump) {
          g.lineTo(s.x, s.y);
        } else {
          g.moveTo(s.x, s.y);
        }
        prev = s;
      }
      g.stroke();
      g.restore();
    });
  }

  function drawCompositionGuides(g, width, height, cx0, cy0) {
    if (state.show.centerCross) {
      g.save();
      g.strokeStyle = state.isDark ? 'rgba(148,163,184,0.35)' : 'rgba(71,85,105,0.35)';
      g.lineWidth = 1;
      g.beginPath();
      g.moveTo(cx0 - 12, cy0); g.lineTo(cx0 + 12, cy0);
      g.moveTo(cx0, cy0 - 12); g.lineTo(cx0, cy0 + 12);
      g.stroke();
      g.restore();
    }

    const frame = getActiveFrameRect(width, height, false);
    const { fx, fy, fw, fh } = frame;
    if (state.cropRatio !== 'none') {
      g.save();
      g.fillStyle = 'rgba(0,0,0,0.22)';
      g.fillRect(0, 0, width, fy);
      g.fillRect(0, fy + fh, width, height - (fy + fh));
      g.fillRect(0, fy, fx, fh);
      g.fillRect(fx + fw, fy, width - (fx + fw), fh);
      g.strokeStyle = state.cropRatio === 'moss' ? '#a78bfa' : '#38bdf8';
      g.lineWidth = 1.5;
      g.strokeRect(fx, fy, fw, fh);
      if (state.cropRatio === 'moss') {
        const resVal = state.mossRes || '1024x1536';
        const txt = `MOSS 取景框 ${resVal.replace('x', '×')}`;
        g.font = '600 10px monospace';
        const tw = g.measureText(txt).width;
        g.fillStyle = '#a78bfa';
        g.fillText(txt, fx + fw - tw - 6, Math.max(14, fy - 7));
      }
      g.restore();
    }

    if (state.show.thirds) {
      g.save();
      g.strokeStyle = state.isDark ? 'rgba(251,191,36,0.35)' : 'rgba(217,119,6,0.35)';
      g.lineWidth = 1;
      g.setLineDash([5, 5]);
      g.beginPath();
      for (let i = 1; i <= 2; i++) {
        g.moveTo(fx + (fw * i) / 3, fy); g.lineTo(fx + (fw * i) / 3, fy + fh);
        g.moveTo(fx, fy + (fh * i) / 3); g.lineTo(fx + fw, fy + (fh * i) / 3);
      }
      g.stroke();
      g.restore();
    }
  }

  // =========================================================================
  // 5.5. MOSS SPATIAL & OPTICAL COMPILER (EXACT yxyx, OPTICS, YAW, LIGHT, 2D BOXES)
  // =========================================================================
  const UNIT_TO_M = 1.70 / 2.12; // 170cm mannequin = 2.12 world units

  function _degToClockStr(rawDeg) {
    const deg = ((rawDeg % 360) + 360) % 360;
    const totalMins = Math.round((deg / 360) * 720) % 720;
    let adjHrs = Math.floor(totalMins / 60);
    let adjMins = Math.round((totalMins % 60) / 15) * 15;
    if (adjMins === 60) { adjHrs = (adjHrs + 1) % 12; adjMins = 0; }
    if (adjHrs === 0) adjHrs = 12;
    return `${String(adjHrs).padStart(2, '0')}:${String(adjMins).padStart(2, '0')}`;
  }

  function getLightInfo() {
    const deg = ((state.lightClockDeg % 360) + 360) % 360;
    const clock = _degToClockStr(deg);
    const elev = Math.round(state.lightElevDeg);
    let role = 'side';
    if (elev >= 65) role = 'top-down';
    else if (deg >= 150 && deg <= 210) role = 'front';
    else if (deg <= 30 || deg >= 330) role = 'rim-back';
    else if ((deg > 30 && deg < 75) || (deg > 285 && deg < 330)) role = 'side-back';
    else if ((deg >= 75 && deg <= 115) || (deg >= 245 && deg <= 285)) role = 'side';
    else role = 'side-front';

    const shape = state.lightShape || 'directional_sun';
    const intensity = state.lightIntensity || 'medium';
    const colorTemp = state.lightColorTemp || 'neutral';
    let hardness = state.lightHardness || '';
    if (!hardness) {
      if (shape === 'overcast_diffused') hardness = 'soft_wrap';
      else if (shape === 'overhead_strip' || shape === 'practical_lamp' || shape === 'neon_sign') hardness = 'soft_penumbra';
      else hardness = 'crisp_edge';
    }

    const towardClock = _degToClockStr(deg + 180);
    const isDiffused = shape === 'overcast_diffused' || hardness === 'soft_wrap';
    const shadowRatio = isDiffused
      ? 0
      : Number((1 / Math.tan(clamp(elev, 8, 85) * DEG)).toFixed(2));
    const shadowEdge = isDiffused
      ? 'diffused_ambient'
      : (hardness === 'crisp_edge' ? 'crisp' : 'soft');

    return {
      clock,
      elevation_deg: elev,
      light_role: role,
      shape,
      intensity,
      hardness,
      color_temp: colorTemp,
      cast_shadow: {
        toward_clock: towardClock,
        length_ratio: shadowRatio,
        edge: shadowEdge
      }
    };
  }

  function wrapAngle180(deg) {
    let a = ((deg + 180) % 360 + 360) % 360 - 180;
    return Math.round(a);
  }

  function compileMossLayout(width, height) {
    const cx0 = width * 0.5;
    const cy0 = height * 0.5;
    const scale = getScaleFactor(width, height);
    const basis = getCameraBasis(state.yaw, state.pitch, state.roll);
    const camPos = getCameraPosition(basis);
    const groundY = GROUND_Y;
    const pA = PROJ_MAP[state.projA];

    // 1. Camera optical translation + anti-misread center_pole & has_circular_mask
    const equivFocal = state.fov >= 175
      ? Math.max(6, Math.round(12 / (state.fov * DEG / Math.PI)))
      : Math.max(8, Math.round(18 / Math.tan((state.fov * 0.5) * DEG)));
    const hDir = { x: Math.sin(state.yaw * DEG), y: 0, z: Math.cos(state.yaw * DEG) };
    const hScreen = projectWorldDirToScreen(hDir.x, hDir.y, hDir.z, basis, cx0, cy0, scale);
    const horizonYRatio = hScreen ? Number(clamp(hScreen.y / height, -0.5, 1.5).toFixed(2)) : 0.5;
    const camHeightM = Number(((camPos.y - groundY) * UNIT_TO_M).toFixed(2));
    const projLabel = state.blendEnabled
      ? `${pA.name} <-> ${PROJ_MAP[state.projB].name} (${Math.round(state.blendWeight * 100)}%)`
      : pA.name;

    // Auto-detect center_pole: "+Y_zenith_inward" | "-Y_nadir_outward" | "forward"
    const isRectilinearSingle = RECTILINEAR_PROJS.has(state.projA) && !state.blendEnabled;
    const centerDir = (state.projA === 'tiny_planet' && !state.blendEnabled) ? basis.up : basis.fwd;
    const centerPole = isRectilinearSingle
      ? 'forward'
      : (centerDir.y > 0.65 ? '+Y_zenith_inward' : (centerDir.y < -0.65 ? '-Y_nadir_outward' : 'forward'));

    // Auto-detect has_circular_mask: check if spherical boundary falls inside frame corners
    const boundedProjs = new Set(['ortho_sphere', 'equidistant', 'equisolid', 'thoby', 'six_point', 'dual_fisheye', 'aitoff', 'hammer', 'mollweide', 'sinusoidal']);
    let hasCircularMask = false;
    if (boundedProjs.has(state.projA) && !state.blendEnabled) {
      const halfDiag = Math.hypot(width * 0.5, height * 0.5);
      if (state.projA === 'ortho_sphere') {
        hasCircularMask = scale * 1.0 < halfDiag * 0.98;
      } else {
        const testPts = [[4, 4], [width - 4, 4], [4, height - 4], [width - 4, height - 4]];
        hasCircularMask = testPts.some(([tx, ty]) => unprojectScreenToCamDir(tx, ty, cx0, cy0, scale) === null);
      }
    }

    // 2. Project all 3D scene objects for exact yxyx bbox + head_bbox + depth_m + relative angles
    const isParallelProj = pA.isParallel && !state.blendEnabled;
    const useNearClipBbox = !isParallelProj && !state.blendEnabled && RECTILINEAR_PROJS.has(state.projA);
    const normToQuadrant = (nx, ny) => {
      const col = nx < 0.33 ? 'left' : (nx > 0.67 ? 'right' : 'center');
      const row = ny < 0.33 ? 'upper' : (ny > 0.67 ? 'lower' : 'mid');
      return (row === 'mid' && col === 'center') ? 'center' : `${row}-${col}`;
    };

    const compiledObjs = [];
    const objMetaByLabel = new Map();
    state.sceneObjects.forEach(obj => {
      const handles = obj.type === 'human' ? [] : null;
      const parts = obj.type === 'human'
        ? buildHumanMannequin(obj, handles)
        : (obj.type === 'frame'
          ? buildHollowFrame(obj)
          : [buildOrientedBox(obj.id, [0, 0, 0], [obj.sx, obj.sy, obj.sz], [0, 0, 0], { x: obj.x, y: obj.y, z: obj.z }, [obj.rotX || 0, obj.rotY || 0, obj.rotZ || 0], obj.scale || 1)]);
      const projPolys = [];
      parts.forEach(part => {
        part.faces.forEach(f => {
          const rawPoly = f.idx.map(i => part.verts[i]);
          const fPts = useNearClipBbox ? clipPolygonNearPlane(rawPoly, basis, camPos, 0.12) : rawPoly;
          if (fPts.length < 3) return;
          const sp = fPts.map(v => projectWorldPointToScreen(v, basis, cx0, cy0, scale, camPos)).filter(Boolean);
          if (sp.length >= 3) projPolys.push(sp);
        });
      });

      let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      let hMinX = Infinity, hMinY = Infinity, hMaxX = -Infinity, hMaxY = -Infinity;
      let validPts = 0;

      parts.forEach(part => {
        // Clip faces against camera near plane in rectilinear projections; deduplicate edges when unclipped
        const ptsToSample = [];
        if (useNearClipBbox) {
          part.faces.forEach(f => {
            const fPts = clipPolygonNearPlane(f.idx.map(i => part.verts[i]), basis, camPos, 0.12);
            if (fPts.length < 3) return;
            for (let e = 0; e < fPts.length; e++) {
              const a = fPts[e], b = fPts[(e + 1) % fPts.length];
              ptsToSample.push(a);
              ptsToSample.push({ x: (a.x + b.x) * 0.5, y: (a.y + b.y) * 0.5, z: (a.z + b.z) * 0.5 });
            }
          });
        } else {
          for (let vi = 0; vi < part.verts.length; vi++) ptsToSample.push(part.verts[vi]);
          const edges = [[0,1],[1,2],[2,3],[3,0],[4,5],[5,6],[6,7],[7,4],[0,4],[1,5],[2,6],[3,7]];
          for (let ei = 0; ei < edges.length; ei++) {
            const a = part.verts[edges[ei][0]], b = part.verts[edges[ei][1]];
            for (let s = 1; s <= 3; s++) {
              const t = s * 0.25;
              ptsToSample.push({ x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t, z: a.z + (b.z - a.z) * t });
            }
          }
        }
        ptsToSample.forEach(v => {
          const sp = projectWorldPointToScreen(v, basis, cx0, cy0, scale, camPos);
          if (!sp) return;
          validPts++;
          if (sp.x < minX) minX = sp.x;
          if (sp.x > maxX) maxX = sp.x;
          if (sp.y < minY) minY = sp.y;
          if (sp.y > maxY) maxY = sp.y;
          if (part.isHead) {
            if (sp.x < hMinX) hMinX = sp.x;
            if (sp.x > hMaxX) hMaxX = sp.x;
            if (sp.y < hMinY) hMinY = sp.y;
            if (sp.y > hMaxY) hMaxY = sp.y;
          }
        });
      });

      if (!validPts || maxX < 0 || minX > width || maxY < 0 || minY > height) return;

      const clipped = [];
      if (minY < 0) clipped.push('top');
      if (maxY > height) clipped.push('bottom');
      if (minX < 0) clipped.push('left');
      if (maxX > width) clipped.push('right');

      const bbox = [
        clamp(Math.round(minY), 0, height),
        clamp(Math.round(minX), 0, width),
        clamp(Math.round(maxY), 0, height),
        clamp(Math.round(maxX), 0, width)
      ];

      const distUnits = Math.hypot(obj.x - camPos.x, obj.y - camPos.y, obj.z - camPos.z);
      const depthM = Number((distUnits * UNIT_TO_M).toFixed(2));

      const entry = {
        label: obj.name || obj.id,
        kind: obj.type === 'human' ? 'mannequin' : (obj.type === 'frame' ? 'frame' : (obj.type === 'plane' ? 'plane' : 'box')),
        z_order: 1,
        depth_m: depthM,
        bbox_yxyx: bbox,
        clipped_edges: clipped
      };

      if (obj.type === 'human') {
        entry.pose = obj.poseLabel || POSE_NAME_MAP[obj.pose] || obj.pose || '自然站立';
        entry.height_cm = obj.height_cm || Math.round((obj.scale || 1) * 170);
        if (Number.isFinite(hMinX)) {
          entry.head_bbox_yxyx = [
            clamp(Math.round(hMinY), 0, height),
            clamp(Math.round(hMinX), 0, width),
            clamp(Math.round(hMaxY), 0, height),
            clamp(Math.round(hMaxX), 0, width)
          ];
        }
        entry.screen_height_ratio = Number(((bbox[2] - bbox[0]) / height).toFixed(2));
        // Relative yaw to camera: 0° = facing directly at camera, 90° = pure profile, 180° = back turned
        const toCamDeg = Math.atan2(camPos.x - obj.x, camPos.z - obj.z) * RAD;
        const bodyYaw = wrapAngle180((obj.rotY || 0) - toCamDeg);
        const j = obj.joints || {};
        const headYaw = wrapAngle180(bodyYaw + (j.headYaw || 0));
        entry.body_yaw_deg = bodyYaw;
        entry.head_yaw_deg = headYaw;
        entry.head_pitch_deg = Math.round((j.headPitch || 0) + (j.torsoPitch || 0) * 0.4);
      }

      objMetaByLabel.set(entry.label, { obj, handles, projPolys, entry });
      compiledObjs.push(entry);
    });

    // Sort nearest -> farthest and assign z_order
    compiledObjs.sort((a, b) => a.depth_m - b.depth_m);
    compiledObjs.forEach((o, i) => { o.z_order = i + 1; });

    // 2.5. Compute semantic limb_anchors for mannequins (with 2D polygon occlusion against closer props)
    const LANDMARK_KEYS = [
      ['lArm_end', 'left_hand'],
      ['rArm_end', 'right_hand'],
      ['lLeg_mid', 'left_knee'],
      ['rLeg_mid', 'right_knee'],
      ['lLeg_end', 'left_foot'],
      ['rLeg_end', 'right_foot']
    ];
    compiledObjs.forEach(entry => {
      if (entry.kind !== 'mannequin') return;
      const meta = objMetaByLabel.get(entry.label);
      if (!meta || !meta.handles || !meta.handles.length) return;
      const hMap = new Map(meta.handles.map(h => [h.key, h.world]));

      const projectLandmark = (wPt) => {
        if (!wPt) return null;
        const sp = projectWorldPointToScreen(wPt, basis, cx0, cy0, scale, camPos);
        const dM = Number((Math.hypot(wPt.x - camPos.x, wPt.y - camPos.y, wPt.z - camPos.z) * UNIT_TO_M).toFixed(2));
        if (!sp) return { status: 'behind_camera', depth_m: dM };
        const nx = Number((sp.x / width).toFixed(2));
        const ny = Number((sp.y / height).toFixed(2));
        let status = 'visible';
        if (sp.y > height) status = 'clipped_bottom';
        else if (sp.y < 0) status = 'clipped_top';
        else if (sp.x < 0) status = 'clipped_left';
        else if (sp.x > width) status = 'clipped_right';
        else {
          for (const fg of compiledObjs) {
            if (fg.label === entry.label) continue;
            if (fg.depth_m >= dM - 0.05) continue;
            const fgMeta = objMetaByLabel.get(fg.label);
            if (fgMeta && fgMeta.projPolys.some(poly => pointInPoly(sp.x, sp.y, poly))) {
              status = `occluded_by:${fg.label}`;
              break;
            }
          }
        }
        return {
          quadrant: normToQuadrant(clamp(nx, 0, 1), clamp(ny, 0, 1)),
          norm_xy: [nx, ny],
          status
        };
      };

      const landmarks = {};
      LANDMARK_KEYS.forEach(([hKey, outKey]) => {
        const info = projectLandmark(hMap.get(hKey));
        if (info) landmarks[outKey] = info;
      });

      const headInfo = projectLandmark(hMap.get('head'));
      const lf = landmarks.left_foot, rf = landmarks.right_foot;
      let feetX = null, feetY = null;
      if (lf && lf.norm_xy && rf && rf.norm_xy) {
        feetX = (lf.norm_xy[0] + rf.norm_xy[0]) * 0.5;
        feetY = (lf.norm_xy[1] + rf.norm_xy[1]) * 0.5;
      } else if (lf && lf.norm_xy) {
        feetX = lf.norm_xy[0]; feetY = lf.norm_xy[1];
      } else if (rf && rf.norm_xy) {
        feetX = rf.norm_xy[0]; feetY = rf.norm_xy[1];
      }

      let bodyAxis = 'right-side-up';
      if (headInfo && headInfo.norm_xy && feetX !== null) {
        const dx = feetX - headInfo.norm_xy[0];
        const dy = feetY - headInfo.norm_xy[1];
        const orient = dy < -0.08
          ? 'upside-down'
          : (Math.abs(dy) < 0.12 && Math.abs(dx) > 0.15 ? 'horizontal' : 'right-side-up');
        const feetQuad = normToQuadrant(clamp(feetX, 0, 1), clamp(feetY, 0, 1));
        bodyAxis = `head(${headInfo.quadrant}) -> feet(${feetQuad}) [${orient}]`;
      }

      entry.limb_anchors = {
        body_axis: bodyAxis,
        landmarks
      };
    });

    // 2.6. Compute compact ground-truth spatial_relations (rests_on + human-relative depth/side/overlap)
    const spatialRelations = [];
    const seenSupport = new Set();
    compiledObjs.forEach(a => {
      const mA = objMetaByLabel.get(a.label);
      if (!mA) return;
      if (mA.obj._stackOn) {
        const tgt = compiledObjs.find(b => b.label === mA.obj._stackOn || (objMetaByLabel.get(b.label)?.obj?.id === mA.obj._stackOn));
        if (tgt) {
          const key = `${a.label}->${tgt.label}`;
          seenSupport.add(key);
          spatialRelations.push({
            subject: a.label,
            relation: 'rests_on',
            target: tgt.label,
            contact: 'flush_stackOn'
          });
        }
      }
      // Geometric contact detection for non-stacked props resting on boxes/planes
      if (a.kind !== 'mannequin') {
        const bA = getObjectWorldYBounds(mA.obj);
        compiledObjs.forEach(b => {
          if (b.label === a.label || b.kind === 'mannequin') return;
          const key = `${a.label}->${b.label}`;
          if (seenSupport.has(key)) return;
          const mB = objMetaByLabel.get(b.label);
          if (!mB) return;
          const bB = getObjectWorldYBounds(mB.obj);
          if (Math.abs(bA.minY - bB.maxY) <= 0.08) {
            const halfAx = (mA.obj.sx || 0.4) * (mA.obj.scale || 1) * 0.5;
            const halfAz = (mA.obj.sz || 0.4) * (mA.obj.scale || 1) * 0.5;
            const halfBx = (mB.obj.sx || 0.4) * (mB.obj.scale || 1) * 0.5;
            const halfBz = (mB.obj.sz || 0.4) * (mB.obj.scale || 1) * 0.5;
            if (Math.abs(mA.obj.x - mB.obj.x) <= halfAx + halfBx + 0.05 && Math.abs(mA.obj.z - mB.obj.z) <= halfAz + halfBz + 0.05) {
              seenSupport.add(key);
              spatialRelations.push({
                subject: a.label,
                relation: 'rests_on',
                target: b.label,
                contact: 'geometric_support'
              });
            }
          }
        });
      }
    });

    const humansForRel = compiledObjs.filter(o => o.kind === 'mannequin');
    humansForRel.forEach(h => {
      const hCx = (h.bbox_yxyx[1] + h.bbox_yxyx[3]) * 0.5;
      const hCy = (h.bbox_yxyx[0] + h.bbox_yxyx[2]) * 0.5;
      compiledObjs.forEach(other => {
        if (other.label === h.label) return;
        const dd = Number((other.depth_m - h.depth_m).toFixed(2));
        const rel = dd < -0.05 ? 'in_front_of' : (dd > 0.05 ? 'behind' : 'beside');
        const oCx = (other.bbox_yxyx[1] + other.bbox_yxyx[3]) * 0.5;
        const oCy = (other.bbox_yxyx[0] + other.bbox_yxyx[2]) * 0.5;
        const dx = (oCx - hCx) / width;
        const dy = (oCy - hCy) / height;
        const horiz = dx < -0.06 ? 'left' : (dx > 0.06 ? 'right' : 'center');
        const vert = dy < -0.06 ? 'above' : (dy > 0.06 ? 'below' : 'level');
        const overlaps2d = Math.min(h.bbox_yxyx[3], other.bbox_yxyx[3]) > Math.max(h.bbox_yxyx[1], other.bbox_yxyx[1])
          && Math.min(h.bbox_yxyx[2], other.bbox_yxyx[2]) > Math.max(h.bbox_yxyx[0], other.bbox_yxyx[0]);
        spatialRelations.push({
          subject: other.label,
          relation: rel,
          target: h.label,
          depth_delta_m: Math.abs(dd),
          screen_offset: `${vert}_${horiz}`,
          overlaps_2d: overlaps2d
        });
      });
    });

    const pitchRounded = Math.round(state.pitch);
    const pitchConstraints = pitchRounded <= -15
      ? ['forbid_ceiling_fixtures', 'dominant_ground_or_table_plane']
      : (pitchRounded >= 10
        ? ['require_upper_sky_or_roofline', 'forbid_overhead_floor_lines']
        : ['eye_level_horizon_anchored']);

    const out = {
      canvas: { width, height },
      camera: {
        projection: projLabel,
        cam_mode: state.camMode,
        equiv_focal_mm: equivFocal,
        height_m: camHeightM,
        pitch_deg: pitchRounded,
        roll_deg: Math.round(state.roll),
        horizon_y_ratio: horizonYRatio,
        center_pole: centerPole,
        has_circular_mask: hasCircularMask,
        distortion_cue: (pA.cue || DISTORTION_CUES[state.projA] || 'custom perspective projection'),
        pitch_constraints: pitchConstraints
      },
      light: getLightInfo(),
      objects: compiledObjs,
      spatial_relations: spatialRelations
    };

    if (state.layout2dBoxes.length) {
      out.layout_boxes = state.layout2dBoxes.map(b => ({
        label: b.label,
        kind: b.kind,
        layer: b.layer,
        bbox_yxyx: [
          clamp(Math.round(b.ny1 * height), 0, height),
          clamp(Math.round(b.nx1 * width), 0, width),
          clamp(Math.round(b.ny2 * height), 0, height),
          clamp(Math.round(b.nx2 * width), 0, width)
        ]
      }));
    }

    // Complete 1-sentence composition summary at the very end of the MOSS Layout JSON
    const aspectWord = height > width ? '竖版' : (width > height ? '横版' : '方形');
    const poleNote = isRectilinearSingle
      ? (pitchRounded <= -35 ? '、大俯角直线性汇聚' : (pitchRounded >= 35 ? '、大仰角直线性汇聚' : ''))
      : (centerPole === '+Y_zenith_inward' ? '、向心仰天兔洞汇聚' : (centerPole === '-Y_nadir_outward' ? '、离心小行星发散' : ''));
    const maskNote = hasCircularMask ? '（带纯黑球面圆框）' : '';
    const rollNote = Math.abs(Math.round(state.roll)) >= 3 ? `、荷兰角${Math.round(state.roll)}°` : '';
    const light = out.light;
    const shadowNote = light.cast_shadow && light.cast_shadow.length_ratio > 0
      ? `・投影朝向${light.cast_shadow.toward_clock}（影长比${light.cast_shadow.length_ratio}x/${light.cast_shadow.edge}）`
      : '・漫射柔影';
    const humans = compiledObjs.filter(o => o.kind === 'mannequin');
    const props = compiledObjs.filter(o => o.kind !== 'mannequin');
    const humanDesc = humans.length
      ? humans.map(h => `${h.label}（${h.height_cm}cm・${h.pose}・景别占画高${Math.round(h.screen_height_ratio * 100)}%・躯干偏航${h.body_yaw_deg}°/头部偏航${h.head_yaw_deg}°${h.clipped_edges.length ? '・裁切' + h.clipped_edges.join('/') : ''}）`).join('、')
      : '无人物';
    const propDesc = props.length ? `，搭配${props.length}个前景/背景体块（${props.map(p => p.label).join('、')}）` : '';
    const l2dDesc = out.layout_boxes ? `，并预设${out.layout_boxes.length}个2D排版占位框（${out.layout_boxes.map(b => `${b.label}[${b.layer}]`).join('、')}）` : '';

    out.composition_summary = `${width}×${height}${aspectWord}构图，采用${projLabel}（等效${equivFocal}mm、机位高${camHeightM}m、俯仰${pitchRounded}°${rollNote}、地平线位于画高${horizonYRatio}处${poleNote}）${maskNote}，主光位于${light.clock}方位仰角${light.elevation_deg}°（${light.light_role}/${light.shape}/${light.intensity}${shadowNote}）；画面由近及远安排了${humanDesc}${propDesc}${l2dDesc}。`;

    return out;
  }

  function getActiveFrameRect(width, height, isExport = false) {
    if (isExport || state.cropRatio === 'none') {
      return { fx: 0, fy: 0, fw: width, fh: height };
    }
    let target = 1;
    if (state.cropRatio === 'moss') {
      const resVal = state.mossRes || '1024x1536';
      const [mw, mh] = resVal.split('x').map(Number);
      target = (mw || 1024) / (mh || 1536);
    } else {
      const [rw, rh] = state.cropRatio.split(':').map(Number);
      target = (rw || 16) / (rh || 9);
    }
    const pad = 28;
    const availW = Math.max(40, width - pad * 2);
    const availH = Math.max(40, height - pad * 2);
    let fw, fh;
    if (availW / availH > target) {
      fh = availH; fw = fh * target;
    } else {
      fw = availW; fh = fw / target;
    }
    return { fx: (width - fw) * 0.5, fy: (height - fh) * 0.5, fw, fh };
  }

  function drawLayout2DBoxes(g, frame, layerFilter, lineScale) {
    state.layout2dBoxes.filter(b => b.layer === layerFilter).forEach(b => {
      const x = frame.fx + b.nx1 * frame.fw;
      const y = frame.fy + b.ny1 * frame.fh;
      const w = (b.nx2 - b.nx1) * frame.fw;
      const h = (b.ny2 - b.ny1) * frame.fh;
      const col = b.kind === 'text_title' ? '#e879f9' : (b.kind === 'text_sub' ? '#38bdf8' : '#94a3b8');
      g.save();
      g.fillStyle = col;
      g.globalAlpha = b.layer === 'behind' ? 0.16 : 0.12;
      g.fillRect(x, y, w, h);
      g.globalAlpha = 0.85;
      g.strokeStyle = col;
      g.lineWidth = 1.6 * lineScale;
      g.setLineDash([6 * lineScale, 4 * lineScale]);
      g.strokeRect(x, y, w, h);
      g.setLineDash([]);
      g.font = `600 ${11 * lineScale}px Inter, sans-serif`;
      g.fillStyle = col;
      g.fillText(`${b.label} [${b.layer === 'behind' ? '后层' : '前层'}]`, x + 5 * lineScale, y + 14 * lineScale);
      g.restore();
    });
  }

  function drawMossBboxOverlay(g, frame, lineScale, precompiled = null) {
    const compiled = (precompiled && precompiled.canvas && precompiled.canvas.width === frame.fw && precompiled.canvas.height === frame.fh)
      ? precompiled
      : compileMossLayout(frame.fw, frame.fh);
    g.save();
    compiled.objects.forEach(o => {
      const [y1, x1, y2, x2] = o.bbox_yxyx;
      const ox1 = frame.fx + x1, oy1 = frame.fy + y1;
      const col = o.kind === 'mannequin' ? '#f59e0b' : '#38bdf8';
      g.strokeStyle = col;
      g.lineWidth = 2 * lineScale;
      g.strokeRect(ox1, oy1, x2 - x1, y2 - y1);

      const tag = `#${o.z_order} ${o.label} (${o.depth_m}m)`;
      g.font = `700 ${11 * lineScale}px monospace`;
      const tw = g.measureText(tag).width + 10 * lineScale;
      const th = 16 * lineScale;
      const ty = Math.max(frame.fy, oy1 - th);
      g.fillStyle = col;
      g.fillRect(ox1, ty, tw, th);
      g.fillStyle = '#0f172a';
      g.fillText(tag, ox1 + 5 * lineScale, ty + 12 * lineScale);

      if (o.head_bbox_yxyx) {
        const [hy1, hx1, hy2, hx2] = o.head_bbox_yxyx;
        g.strokeStyle = '#10b981';
        g.lineWidth = 1.5 * lineScale;
        g.setLineDash([4 * lineScale, 3 * lineScale]);
        g.strokeRect(frame.fx + hx1, frame.fy + hy1, hx2 - hx1, hy2 - hy1);
        g.setLineDash([]);
      }
    });
    g.restore();
  }

  let lastJointHandles = [];
  let activeJointHandle = null;
  let lastGizmoGeometry = null; // { origin, axes: [{ axis, end, color }], ringPts, mode }
  let hoveredGizmoAxis = null;  // 'x' | 'y' | 'z' | 'center' | 'rotY' | null
  let activeGizmoAxis = null;
  let gizmoDeltaLabel = '';
  let lastCompassHits = [];     // [{ label, x, y, yaw, pitch }]

  function pushSceneUndo() {
    const snap = JSON.stringify(state.sceneObjects);
    if (state.sceneUndoStack.length && state.sceneUndoStack[state.sceneUndoStack.length - 1] === snap) return;
    state.sceneUndoStack.push(snap);
    if (state.sceneUndoStack.length > 40) state.sceneUndoStack.shift();
    state.sceneRedoStack = [];
  }

  function drawTransformGizmo(g, obj, width, height, basis, cx0, cy0, scale) {
    const o3 = { x: obj.x, y: obj.y, z: obj.z };
    const o2 = projectWorldPointToScreen(o3, basis, cx0, cy0, scale);
    if (!o2) { lastGizmoGeometry = null; return; }

    // Keep gizmo a consistent comfortable visual size on screen regardless of depth!
    const camPos = getCameraPosition(basis);
    const dist = Math.max(1.5, Math.hypot(obj.x - camPos.x, obj.y - camPos.y, obj.z - camPos.z));
    const axisLen = clamp(dist * 0.22, 0.7, 2.2);

    const axisDefs = [
      { axis: 'x', dir: { x: 1, y: 0, z: 0 }, color: '#ef4444', label: 'X' },
      { axis: 'y', dir: { x: 0, y: 1, z: 0 }, color: '#22c55e', label: 'Y' },
      { axis: 'z', dir: { x: 0, y: 0, z: 1 }, color: '#3b82f6', label: 'Z' }
    ];

    const geom = { origin: o2, mode: state.gizmoMode, axes: [], ringPts: [] };
    g.save();

    // If actively dragging an axis, draw Blender's iconic infinite axis guide line!
    if (activeGizmoAxis && ['x', 'y', 'z'].includes(activeGizmoAxis)) {
      const def = axisDefs.find(a => a.axis === activeGizmoAxis);
      const pNeg = projectWorldPointToScreen({ x: o3.x - def.dir.x * 16, y: o3.y - def.dir.y * 16, z: o3.z - def.dir.z * 16 }, basis, cx0, cy0, scale);
      const pPos = projectWorldPointToScreen({ x: o3.x + def.dir.x * 16, y: o3.y + def.dir.y * 16, z: o3.z + def.dir.z * 16 }, basis, cx0, cy0, scale);
      if (pNeg && pPos) {
        g.strokeStyle = def.color;
        g.globalAlpha = 0.55;
        g.lineWidth = 1.5;
        g.setLineDash([6, 4]);
        g.beginPath();
        g.moveTo(pNeg.x, pNeg.y);
        g.lineTo(pPos.x, pPos.y);
        g.stroke();
        g.setLineDash([]);
        g.globalAlpha = 1;
      }
    }

    if (state.gizmoMode === 'rotate') {
      // 3D Horizontal Rotation Ring (Y-Axis Yaw)
      const r = axisLen * 0.95;
      const isHot = hoveredGizmoAxis === 'rotY' || activeGizmoAxis === 'rotY';
      g.beginPath();
      let started = false;
      for (let i = 0; i <= 48; i++) {
        const a = (i / 48) * Math.PI * 2;
        const sp = projectWorldPointToScreen({ x: o3.x + Math.cos(a) * r, y: o3.y, z: o3.z + Math.sin(a) * r }, basis, cx0, cy0, scale);
        if (!sp) continue;
        geom.ringPts.push(sp);
        if (!started) { g.moveTo(sp.x, sp.y); started = true; } else g.lineTo(sp.x, sp.y);
      }
      g.strokeStyle = isHot ? '#fef08a' : '#22c55e';
      g.lineWidth = isHot ? 3.5 : 2.5;
      g.stroke();

      // Forward facing needle showing current rotY
      const rad = (obj.rotY || 0) * DEG;
      const tip = projectWorldPointToScreen({ x: o3.x + Math.sin(rad) * r * 1.15, y: o3.y, z: o3.z + Math.cos(rad) * r * 1.15 }, basis, cx0, cy0, scale);
      if (tip) {
        g.beginPath();
        g.moveTo(o2.x, o2.y);
        g.lineTo(tip.x, tip.y);
        g.strokeStyle = '#f59e0b';
        g.lineWidth = 2;
        g.stroke();
        g.beginPath();
        g.arc(tip.x, tip.y, 4.5, 0, Math.PI * 2);
        g.fillStyle = '#f59e0b';
        g.fill();
      }
    } else {
      // Move or Scale 3D RGB Axis Arrows / Cube Handles
      axisDefs.forEach(def => {
        const end3 = { x: o3.x + def.dir.x * axisLen, y: o3.y + def.dir.y * axisLen, z: o3.z + def.dir.z * axisLen };
        const e2 = projectWorldPointToScreen(end3, basis, cx0, cy0, scale);
        if (!e2) return;
        // Clamp visual screen arrow length between 34px and 92px so it's ALWAYS comfortable to grab!
        const vx = e2.x - o2.x, vy = e2.y - o2.y;
        const vLen = Math.hypot(vx, vy);
        if (vLen < 3) return;
        const clampedLen = clamp(vLen, 42, 82);
        const ux = vx / vLen, uy = vy / vLen;
        const tipX = o2.x + ux * clampedLen, tipY = o2.y + uy * clampedLen;

        geom.axes.push({ axis: def.axis, dir: def.dir, tipX, tipY, ux, uy, color: def.color });

        const isHot = hoveredGizmoAxis === def.axis || activeGizmoAxis === def.axis;
        g.strokeStyle = isHot ? '#ffffff' : def.color;
        g.lineWidth = isHot ? 3.5 : 2.5;
        g.beginPath();
        g.moveTo(o2.x, o2.y);
        g.lineTo(tipX, tipY);
        g.stroke();

        // Arrowhead (Move) or Cube Tip (Scale)
        g.fillStyle = isHot ? '#ffffff' : def.color;
        if (state.gizmoMode === 'scale') {
          g.fillRect(tipX - 4.5, tipY - 4.5, 9, 9);
        } else {
          const ang = Math.atan2(uy, ux);
          g.beginPath();
          g.moveTo(tipX + Math.cos(ang) * 7, tipY + Math.sin(ang) * 7);
          g.lineTo(tipX + Math.cos(ang + 2.5) * 9, tipY + Math.sin(ang + 2.5) * 9);
          g.lineTo(tipX + Math.cos(ang - 2.5) * 9, tipY + Math.sin(ang - 2.5) * 9);
          g.closePath();
          g.fill();
        }
        g.font = '700 10px monospace';
        g.fillText(def.label, tipX + ux * 11 - 3, tipY + uy * 11 + 3);
      });
    }

    // Center white free-ground-move ring
    const isCenterHot = hoveredGizmoAxis === 'center' || activeGizmoAxis === 'center';
    g.beginPath();
    g.arc(o2.x, o2.y, isCenterHot ? 8.5 : 6.5, 0, Math.PI * 2);
    g.fillStyle = isCenterHot ? 'rgba(255,255,255,0.45)' : 'rgba(255,255,255,0.18)';
    g.fill();
    g.strokeStyle = '#ffffff';
    g.lineWidth = 1.8;
    g.stroke();

    // Live Blender delta badge while dragging
    if (activeGizmoAxis && gizmoDeltaLabel) {
      g.font = '700 11px monospace';
      const tw = g.measureText(gizmoDeltaLabel).width + 12;
      g.fillStyle = 'rgba(15,23,42,0.92)';
      g.strokeStyle = '#38bdf8';
      g.lineWidth = 1;
      g.beginPath();
      g.roundRect(o2.x + 14, o2.y - 26, tw, 20, 6);
      g.fill();
      g.stroke();
      g.fillStyle = '#e0f2fe';
      g.fillText(gizmoDeltaLabel, o2.x + 20, o2.y - 12);
    }

    g.restore();
    lastGizmoGeometry = geom;
  }

  function hitTestGizmo(sx, sy) {
    if (!lastGizmoGeometry) return null;
    const o = lastGizmoGeometry.origin;
    if (Math.hypot(sx - o.x, sy - o.y) <= 11) return 'center';
    if (lastGizmoGeometry.mode === 'rotate') {
      for (const p of lastGizmoGeometry.ringPts) {
        if (Math.hypot(sx - p.x, sy - p.y) <= 12) return 'rotY';
      }
      return null;
    }
    // Check distance to each axis line segment
    let best = null, bestD = 12;
    lastGizmoGeometry.axes.forEach(a => {
      const dx = a.tipX - o.x, dy = a.tipY - o.y;
      const len2 = dx * dx + dy * dy || 1;
      const t = clamp(((sx - o.x) * dx + (sy - o.y) * dy) / len2, 0.12, 1.15);
      const px = o.x + dx * t, py = o.y + dy * t;
      const d = Math.hypot(sx - px, sy - py);
      if (d < bestD) { bestD = d; best = a.axis; }
    });
    return best;
  }

  // Blender-Style Top-Right 3D Orientation Axis Compass
  function drawViewAxisCompass(g, width, height, basis) {
    const cx = width - 46, cy = 48, R = 26;
    lastCompassHits = [];
    const dirs = [
      { label: 'X',  v: { x: 1, y: 0, z: 0 },  color: '#ef4444', yaw: -90, pitch: 0 },
      { label: 'Y',  v: { x: 0, y: 1, z: 0 },  color: '#22c55e', yaw: 0,   pitch: -86 },
      { label: 'Z',  v: { x: 0, y: 0, z: 1 },  color: '#3b82f6', yaw: 180, pitch: 0 },
      { label: '-Z', v: { x: 0, y: 0, z: -1 }, color: '#60a5fa', yaw: 0,   pitch: 0 }
    ].map(d => {
      const c = worldToCam(d.v, basis);
      return { ...d, sx: cx + c.x * R, sy: cy - c.y * R, depth: c.z };
    }).sort((a, b) => a.depth - b.depth);

    g.save();
    g.beginPath();
    g.arc(cx, cy, R + 10, 0, Math.PI * 2);
    g.fillStyle = 'rgba(15,23,42,0.62)';
    g.fill();
    g.strokeStyle = 'rgba(148,163,184,0.28)';
    g.lineWidth = 1;
    g.stroke();

    dirs.forEach(d => {
      const isPos = !d.label.startsWith('-');
      if (isPos) {
        g.beginPath();
        g.moveTo(cx, cy);
        g.lineTo(d.sx, d.sy);
        g.strokeStyle = d.color;
        g.lineWidth = 2;
        g.stroke();
      }
      g.beginPath();
      g.arc(d.sx, d.sy, isPos ? 7.5 : 5.5, 0, Math.PI * 2);
      g.fillStyle = isPos ? d.color : 'rgba(59,130,246,0.35)';
      g.fill();
      if (!isPos) { g.strokeStyle = d.color; g.lineWidth = 1.2; g.stroke(); }
      g.font = '700 8px monospace';
      g.fillStyle = '#ffffff';
      g.textAlign = 'center';
      g.textBaseline = 'middle';
      g.fillText(d.label, d.sx, d.sy + 0.5);
      lastCompassHits.push({ x: d.sx, y: d.sy, yaw: d.yaw, pitch: d.pitch, label: d.label });
    });
    g.restore();
  }

  const JOINT_CONFIG = {
    torso:     { name: '躯干/腰',    tab: 'torso', x: 'torsoPitch', y: 'torsoYaw',  z: 'torsoRoll',   pitchSign:  1, signZ:  1, mirror: false },
    head:      { name: '头部',       tab: 'torso', x: 'headPitch',  y: 'headYaw',   z: 'headRoll',    pitchSign:  1, signZ:  1, mirror: false },
    lArm_root: { name: '左肩(大臂)', tab: 'arms',  x: 'lArmPitch',  y: 'lArmTwist', z: 'lArmSpread',  pitchSign:  1, signZ: -1, mirror: true },
    rArm_root: { name: '右肩(大臂)', tab: 'arms',  x: 'rArmPitch',  y: 'rArmTwist', z: 'rArmSpread',  pitchSign:  1, signZ:  1, mirror: true },
    lArm_mid:  { name: '左肘(小臂)', tab: 'arms',  x: 'lElbow',     y: null,        z: 'lElbowSwing', pitchSign:  1, signZ: -1, mirror: true },
    rArm_mid:  { name: '右肘(小臂)', tab: 'arms',  x: 'rElbow',     y: null,        z: 'rElbowSwing', pitchSign:  1, signZ:  1, mirror: true },
    lLeg_root: { name: '左髋(大腿)', tab: 'legs',  x: 'lLegPitch',  y: 'lLegTwist', z: 'lLegSpread',  pitchSign:  1, signZ: -1, mirror: true },
    rLeg_root: { name: '右髋(大腿)', tab: 'legs',  x: 'rLegPitch',  y: 'rLegTwist', z: 'rLegSpread',  pitchSign:  1, signZ:  1, mirror: true },
    lLeg_mid:  { name: '左膝(小腿)', tab: 'legs',  x: 'lKnee',      y: null,        z: 'lKneeSwing',  pitchSign: -1, signZ: -1, mirror: true },
    rLeg_mid:  { name: '右膝(小腿)', tab: 'legs',  x: 'rKnee',      y: null,        z: 'rKneeSwing',  pitchSign: -1, signZ:  1, mirror: true }
  };

  let lastJointGizmo = null; // { pivot2, pills: [{ axis, x, y, w, h }] }
  let hoveredJointRing = null; // 'x' | 'y' | 'z' | 'free' | null
  let activeJointRing = null;
  let jointDeltaLabel = '';

  function hitTestJointGizmo(sx, sy) {
    if (!lastJointGizmo) return null;
    for (const pill of lastJointGizmo.pills) {
      if (sx >= pill.x && sx <= pill.x + pill.w && sy >= pill.y && sy <= pill.y + pill.h) {
        return pill.axis;
      }
    }
    return null;
  }

  function drawMannequinJointHandles(g, basis, cx0, cy0, scale) {
    lastJointHandles = [];
    lastJointGizmo = null;
    const sel = state.sceneObjects.find(o => o.id === state.selectedObjectId);
    if (!sel || sel.type !== 'human') return;
    const raw = [];
    buildHumanMannequin(sel, raw);

    let selectedPivot3 = null;
    g.save();
    // Draw all 10 easy-to-grab ball joints (direct click+drag moves ONLY that limb in screen direction!)
    raw.forEach(h => {
      const mappedKey = h.key === 'lArm_end' ? 'lArm_mid' : (h.key === 'rArm_end' ? 'rArm_mid' : (h.key === 'lLeg_end' ? 'lLeg_mid' : (h.key === 'rLeg_end' ? 'rLeg_mid' : h.key)));
      const cfg = JOINT_CONFIG[mappedKey];
      if (!cfg) return;
      const sp = projectWorldPointToScreen(h.world, basis, cx0, cy0, scale);
      if (!sp) return;
      const isPrimarySocket = !!JOINT_CONFIG[h.key];
      const isSel = isPrimarySocket && h.key === state.selectedJointKey;
      if (isSel) selectedPivot3 = h.world;

      lastJointHandles.push({ key: mappedKey, x: sp.x, y: sp.y, isPrimary: isPrimarySocket });

      if (isPrimarySocket) {
        const isLeg = h.key.includes('Leg');
        const col = h.key === 'head' || h.key === 'torso' ? '#38bdf8' : (isLeg ? '#f59e0b' : '#10b981');
        if (isSel) {
          g.beginPath();
          g.arc(sp.x, sp.y, 13, 0, Math.PI * 2);
          g.strokeStyle = 'rgba(255,255,255,0.6)';
          g.lineWidth = 1.5;
          g.setLineDash([3, 3]);
          g.stroke();
          g.setLineDash([]);
        }
        g.beginPath();
        g.arc(sp.x, sp.y, isSel ? 7.5 : 5.2, 0, Math.PI * 2);
        g.fillStyle = isSel ? '#ffffff' : col;
        g.fill();
        g.lineWidth = 2;
        g.strokeStyle = '#0f172a';
        g.stroke();
      }
    });

    // Draw Clean Screen-Space Single-Axis Scrub Pills right above the selected joint (NEVER squashed flat!)
    const jCfg = JOINT_CONFIG[state.selectedJointKey];
    if (selectedPivot3 && jCfg) {
      const p2 = projectWorldPointToScreen(selectedPivot3, basis, cx0, cy0, scale);
      if (p2) {
        const defs = [];
        if (jCfg.x) defs.push({ axis: 'x', label: 'X 屈伸', color: '#ef4444' });
        if (jCfg.z) defs.push({ axis: 'z', label: 'Z 侧摆', color: '#3b82f6' });
        if (jCfg.y) defs.push({ axis: 'y', label: 'Y 扭转', color: '#22c55e' });

        const pillW = 48, pillH = 20, gap = 5;
        const totalW = defs.length * pillW + (defs.length - 1) * gap;
        const startX = p2.x - totalW * 0.5;
        const pillY = p2.y - 44;
        const pills = [];

        // Joint title / live readout above pills
        const title = jointDeltaLabel || `${jCfg.name} · 直接拖白点或左右拖下方单轴`;
        g.font = '700 10px Inter, sans-serif';
        const tw = g.measureText(title).width + 12;
        g.fillStyle = 'rgba(15,23,42,0.92)';
        g.strokeStyle = 'rgba(148,163,184,0.4)';
        g.lineWidth = 1;
        g.beginPath();
        g.roundRect(p2.x - tw * 0.5, pillY - 22, tw, 18, 5);
        g.fill();
        g.stroke();
        g.fillStyle = '#e2e8f0';
        g.textAlign = 'center';
        g.fillText(title, p2.x, pillY - 10);

        defs.forEach((d, idx) => {
          const px = startX + idx * (pillW + gap);
          const isHot = hoveredJointRing === d.axis || activeJointRing === d.axis;
          pills.push({ axis: d.axis, x: px, y: pillY, w: pillW, h: pillH });
          g.fillStyle = isHot ? d.color : 'rgba(15,23,42,0.92)';
          g.strokeStyle = d.color;
          g.lineWidth = isHot ? 2 : 1.4;
          g.beginPath();
          g.roundRect(px, pillY, pillW, pillH, 10);
          g.fill();
          g.stroke();
          g.fillStyle = isHot ? '#ffffff' : d.color;
          g.font = '700 10px Inter, sans-serif';
          g.fillText(d.label, px + pillW * 0.5, pillY + 13.5);
        });
        g.textAlign = 'left';
        lastJointGizmo = { pivot2: p2, pills };
      }
    }
    g.restore();
  }


  function snap16(v, maxV) {
    return clamp(Math.round(v / 16) * 16, 0, maxV);
  }

  function compileMossWithDiagnostics(width, height) {
    const base = compileMossLayout(width, height);
    const warnings = [];
    const humans = base.objects.filter(o => o.kind === 'mannequin');

    humans.forEach(h => {
      if (h.head_bbox_yxyx) {
        h.head_height_ratio = Number(((h.head_bbox_yxyx[2] - h.head_bbox_yxyx[0]) / height).toFixed(3));
      }
    });

    for (let i = 0; i < humans.length; i++) {
      for (let j = i + 1; j < humans.length; j++) {
        const a = humans[i], b = humans[j];
        const shorter = a.height_cm < b.height_cm ? a : b;
        const taller = a.height_cm < b.height_cm ? b : a;
        if (taller.height_cm - shorter.height_cm >= 4) {
          const depthNear = Math.abs(shorter.depth_m - taller.depth_m) <= Math.max(shorter.depth_m, taller.depth_m) * 0.22;
          if (depthNear && shorter.bbox_yxyx[0] < taller.bbox_yxyx[0] - 8) {
            warnings.push(`HEIGHT_INVERSION: ${shorter.label}(${shorter.height_cm}cm) 投影顶边高于 ${taller.label}(${taller.height_cm}cm)，请检查站位深度或地面高度`);
          }
          if (depthNear && shorter.head_height_ratio && taller.head_height_ratio && shorter.head_height_ratio > taller.head_height_ratio * 1.12) {
            warnings.push(`HEAD_SCALE_WARN: ${shorter.label}(${shorter.height_cm}cm) 头部占比(${shorter.head_height_ratio})显著大于 ${taller.label}(${taller.height_cm}cm, ${taller.head_height_ratio})`);
          }
        }
      }
    }

    base.objects.filter(o => o.kind === 'box' || o.kind === 'plane').forEach(o => {
      const [y1, x1, y2, x2] = o.bbox_yxyx;
      const wRatio = (x2 - x1) / width;
      const y1Ratio = y1 / height;
      if (wRatio > 0.65 && y1Ratio >= 0.36 && y1Ratio <= 0.76) {
        warnings.push(`HORIZONTAL_BAR_WARN: ${o.label} 横跨画宽 ${Math.round(wRatio * 100)}% 且顶边位于 ${Math.round(y1Ratio * 100)}% 处——若本意无桌面/台面，MOSS 易将其读成水平桌沿`);
      }
    });

    // Check head occlusion by nearer foreground objects & tiny unreadable character boxes
    humans.forEach(h => {
      const [hy1, hx1, hy2, hx2] = h.bbox_yxyx;
      const bw = hx2 - hx1, bh = hy2 - hy1;
      const headH = h.head_bbox_yxyx ? (h.head_bbox_yxyx[2] - h.head_bbox_yxyx[0]) : 0;
      if (bw < 48 || bh < 48 || (h.head_bbox_yxyx && headH < 24)) {
        warnings.push(`TINY_SUBJECT_WARN: ${h.label} 在画布中过小（全身 ${bw}×${bh}px，头部高 ${headH}px）——MOSS 细节崩坏风险高，建议拉近机位或加大焦段`);
      }
      if (h.head_bbox_yxyx) {
        const [ay1, ax1, ay2, ax2] = h.head_bbox_yxyx;
        const headArea = Math.max(1, (ax2 - ax1) * (ay2 - ay1));
        const basis = getCameraBasis(state.yaw, state.pitch, state.roll);
        const camPos = getCameraPosition(basis);
        const cx0 = width * 0.5, cy0 = height * 0.5;
        const scale = getScaleFactor(width, height);
        const useNearClip = !(PROJ_MAP[state.projA].isParallel && !state.blendEnabled) && !state.blendEnabled && RECTILINEAR_PROJS.has(state.projA);
        base.objects.forEach(fg => {
          if (fg.label === h.label || fg.depth_m >= h.depth_m - 0.08) return;
          const [by1, bx1, by2, bx2] = fg.bbox_yxyx;
          const ix = Math.max(0, Math.min(ax2, bx2) - Math.max(ax1, bx1));
          const iy = Math.max(0, Math.min(ay2, by2) - Math.max(ay1, by1));
          const aabbRatio = (ix * iy) / headArea;
          if (aabbRatio < 0.6) return;
          // Refine with exact 2D projected face polygons (3x3 sample grid inside head_bbox) to avoid false positives on diagonal props
          const fgObj = state.sceneObjects.find(o => (o.name || o.id) === fg.label);
          let ratio = aabbRatio;
          if (fgObj) {
            const parts = fgObj.type === 'human'
              ? buildHumanMannequin(fgObj)
              : (fgObj.type === 'frame'
                ? buildHollowFrame(fgObj)
                : [buildOrientedBox(fgObj.id, [0, 0, 0], [fgObj.sx, fgObj.sy, fgObj.sz], [0, 0, 0], { x: fgObj.x, y: fgObj.y, z: fgObj.z }, [fgObj.rotX || 0, fgObj.rotY || 0, fgObj.rotZ || 0], fgObj.scale || 1)]);
            const polys = [];
            parts.forEach(part => {
              part.faces.forEach(f => {
                const rawPoly = f.idx.map(i => part.verts[i]);
                const fPts = useNearClip ? clipPolygonNearPlane(rawPoly, basis, camPos, 0.12) : rawPoly;
                if (fPts.length < 3) return;
                const sp = fPts.map(v => projectWorldPointToScreen(v, basis, cx0, cy0, scale)).filter(Boolean);
                if (sp.length >= 3) polys.push(sp);
              });
            });
            if (polys.length) {
              let hits = 0, total = 0;
              for (let gy = 0; gy < 3; gy++) {
                for (let gx = 0; gx < 3; gx++) {
                  const px = ax1 + (ax2 - ax1) * ((gx + 0.5) / 3);
                  const py = ay1 + (ay2 - ay1) * ((gy + 0.5) / 3);
                  total++;
                  if (polys.some(poly => pointInPoly(px, py, poly))) hits++;
                }
              }
              ratio = hits / total;
            }
          }
          if (ratio >= 0.6) {
            warnings.push(`HEAD_OCCLUDED_WARN: 前景 ${fg.label}(${fg.depth_m}m) 遮挡了 ${h.label}(${h.depth_m}m) 头部区域 ${Math.round(ratio * 100)}%——易导致 MOSS 吞人或融头`);
          }
        });
      }
    });

    const sortedBgToFg = [...base.objects].sort((a, b) => b.depth_m - a.depth_m);
    const halfW = width * 0.5, halfH = height * 0.5;
    const make2dSkel = (b) => {
      const [y1, x1, y2, x2] = b.bbox_yxyx;
      const sx1 = snap16(x1, width), sy1 = snap16(y1, height);
      const sx2 = Math.max(sx1 + 16, snap16(x2, width));
      const sy2 = Math.max(sy1 + 16, snap16(y2, height));
      const isText = b.kind === 'text_title' || b.kind === 'text_sub';
      const item = {
        label: isText ? 'text' : 'object',
        name: b.label,
        layer: b.layer,
        bbox: [sx1, sy1, Math.min(width, sx2), Math.min(height, sy2)],
        compiled_yxyx_centralized: [
          Math.round(sy1 - halfH),
          Math.round(sx1 - halfW),
          Math.round(Math.min(height, sy2) - halfH),
          Math.round(Math.min(width, sx2) - halfW)
        ],
        caption: ""
      };
      if (isText) item.text = b.text || b.label;
      return item;
    };
    const l2d = base.layout_boxes || [];
    const behindItems = l2d.filter(b => b.layer === 'behind').map(make2dSkel);
    const frontItems = l2d.filter(b => b.layer !== 'behind').map(make2dSkel);
    const objItems = sortedBgToFg.map(o => {
      const [y1, x1, y2, x2] = o.bbox_yxyx;
      const sx1 = snap16(x1, width), sy1 = snap16(y1, height);
      const sx2 = Math.max(sx1 + 16, snap16(x2, width));
      const sy2 = Math.max(sy1 + 16, snap16(y2, height));
      return {
        label: o.kind === 'mannequin' ? 'character' : 'object',
        name: o.label,
        depth_m: o.depth_m,
        bbox: [sx1, sy1, Math.min(width, sx2), Math.min(height, sy2)],
        compiled_yxyx_centralized: [
          Math.round(sy1 - halfH),
          Math.round(sx1 - halfW),
          Math.round(Math.min(height, sy2) - halfH),
          Math.round(Math.min(width, sx2) - halfW)
        ],
        caption: ""
      };
    });
    const skeletonItems = [...behindItems, ...objItems, ...frontItems];

    base.topology_warnings = warnings;
    base.moss_draft_skeleton = {
      width, height,
      bbox_coord_space: 'abs',
      bbox_format: 'xyxy',
      summary: { caption: '' },
      items: skeletonItems
    };
    return base;
  }


  function pointInPoly(px, py, poly) {
    let inside = false;
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const xi = poly[i].x, yi = poly[i].y;
      const xj = poly[j].x, yj = poly[j].y;
      if (((yi > py) !== (yj > py)) && (px < (xj - xi) * (py - yi) / ((yj - yi) || 1e-6) + xi)) {
        inside = !inside;
      }
    }
    return inside;
  }

  function hitTestSceneObject(sx, sy) {
    if (!state.show.cubes) return null;
    for (let i = lastRenderedFaces.length - 1; i >= 0; i--) {
      if (pointInPoly(sx, sy, lastRenderedFaces[i].poly)) {
        return lastRenderedFaces[i].objId;
      }
    }
    return null;
  }

  function intersectScreenAtY(sx, sy, targetY, basis, cx0, cy0, scale) {
    const prevPlane = state.activePlane, prevOff = state.planeOffset;
    state.activePlane = 'xz';
    state.planeOffset = targetY;
    const hit = screenTo3DPlanePoint(sx, sy, basis, cx0, cy0, scale);
    state.activePlane = prevPlane;
    state.planeOffset = prevOff;
    return hit;
  }


  function normalize3(v) {
    const l = Math.hypot(v.x, v.y, v.z) || 1;
    return { x: v.x / l, y: v.y / l, z: v.z / l };
  }

  // Subdivide a geodesic arc on unit sphere between a and b (for curved perspective straight lines!)
  function buildSphereGeodesic(a, b, steps = 28) {
    const pts = [];
    for (let i = 0; i <= steps; i++) {
      const t = i / steps;
      pts.push(normalize3({
        x: a.x * (1 - t) + b.x * t,
        y: a.y * (1 - t) + b.y * t,
        z: a.z * (1 - t) + b.z * t
      }));
    }
    return pts;
  }

  function build3DLine(a, b, steps = 24) {
    const pts = [];
    for (let i = 0; i <= steps; i++) {
      const t = i / steps;
      pts.push({
        x: a.x + (b.x - a.x) * t,
        y: a.y + (b.y - a.y) * t,
        z: a.z + (b.z - a.z) * t
      });
    }
    return pts;
  }

  // Axis snap helper: snaps endpoint toward nearest X, Y, or Z vanishing point on sphere or 3D plane!
  function snapPoint(startPt, curPt, is3D) {
    if (!state.snapAxis) return curPt;
    if (is3D) {
      const dx = Math.abs(curPt.x - startPt.x);
      const dy = Math.abs(curPt.y - startPt.y);
      const dz = Math.abs(curPt.z - startPt.z);
      if (dx >= dy && dx >= dz) return { x: curPt.x, y: startPt.y, z: startPt.z };
      if (dy >= dx && dy >= dz) return { x: startPt.x, y: curPt.y, z: startPt.z };
      return { x: startPt.x, y: startPt.y, z: curPt.z };
    } else {
      // On sphere: project curPt onto the great circle joining startPt and the closest VP (±X, ±Y, ±Z)
      const axes = [{ x: 1, y: 0, z: 0 }, { x: 0, y: 1, z: 0 }, { x: 0, y: 0, z: 1 }];
      let bestPt = curPt, bestDist = Infinity;
      axes.forEach(ax => {
        // Plane normal = startPt x ax
        const nx = startPt.y * ax.z - startPt.z * ax.y;
        const ny = startPt.z * ax.x - startPt.x * ax.z;
        const nz = startPt.x * ax.y - startPt.y * ax.x;
        const nl = Math.hypot(nx, ny, nz);
        if (nl < 1e-4) return;
        const ux = nx / nl, uy = ny / nl, uz = nz / nl;
        const dot = curPt.x * ux + curPt.y * uy + curPt.z * uz;
        const proj = normalize3({ x: curPt.x - dot * ux, y: curPt.y - dot * uy, z: curPt.z - dot * uz });
        const d = Math.hypot(proj.x - curPt.x, proj.y - curPt.y, proj.z - curPt.z);
        if (d < bestDist) { bestDist = d; bestPt = proj; }
      });
      return bestPt;
    }
  }


  function eraseNear(sx, sy, w, h) {
    const basis = getCameraBasis(state.yaw, state.pitch, state.roll);
    const frame = getActiveFrameRect(w, h, false);
    const scale = getScaleFactor(frame.fw, frame.fh);
    const cx0 = frame.fx + frame.fw * 0.5, cy0 = frame.fy + frame.fh * 0.5;
    const thresh = 16;
    const list = state.canvasMode === '3d' ? state.strokes3D : state.sphereStrokes;
    let removed = false;
    for (let i = list.length - 1; i >= 0; i--) {
      const hit = list[i].points.some(pt => {
        const p = state.canvasMode === '3d'
          ? projectWorldPointToScreen(pt, basis, cx0, cy0, scale)
          : projectWorldDirToScreen(pt.x, pt.y, pt.z, basis, cx0, cy0, scale);
        return p && Math.hypot(p.x - sx, p.y - sy) < thresh;
      });
      if (hit) {
        list.splice(i, 1);
        removed = true;
      }
    }
    if (removed) { requestRender(); }
  }



  // ===================== engine state & public helpers =====================
  let needsRender = true;
  state.mossRes = state.mossRes || '1024x1536';
  function requestRender() { needsRender = true; }
  function getState() {
    return {
      projA: state.projA, projB: state.projB, blendEnabled: state.blendEnabled, blendWeight: state.blendWeight,
      fov: state.fov, yaw: state.yaw, pitch: state.pitch, roll: state.roll,
      camMode: state.camMode, camDist: state.camDist, orbitTarget: state.orbitTarget, freeCamPos: state.freeCamPos,
      lightClockDeg: state.lightClockDeg, lightElevDeg: state.lightElevDeg,
      objectCount: state.sceneObjects.length, canvasMode: state.canvasMode, mossRes: state.mossRes, cropRatio: state.cropRatio
    };
  }
  function resetState() {
    Object.assign(state, {
      canvasMode: 'sphere', projA: 'stereographic', projB: 'rect_3pt', blendEnabled: false, blendWeight: 0,
      fov: 150, yaw: 0, pitch: 0, roll: 0, camMode: 'orbit', camDist: 6.5,
      orbitTarget: { x: 0, y: 0, z: 0 }, freeCamPos: { x: 0, y: -0.95, z: -4.5 }, clampAboveGround: true,
      lightClockDeg: 300, lightElevDeg: 16, lightShape: 'directional_sun', lightIntensity: 'medium',
      lightHardness: '', lightColorTemp: 'neutral',
      show: { x: true, y: true, z: true, horizon: true, fovRings: true, diag: false, vp: true, cubes: true, cubeSolid: true, groundGrid: true, shadow: true, thirds: false, centerCross: true },
      layout2dBoxes: [], sceneObjects: [], selectedObjectId: null, selectedObjectIds: [],
      nextObjUid: 1
    });
    state._reservedIds = null;
    return getState();
  }
  function applyLightObject(light) {
    if (!light || typeof light !== 'object') return;
    if (light.clockDeg !== undefined) state.lightClockDeg = light.clockDeg;
    if (light.elevDeg !== undefined) state.lightElevDeg = light.elevDeg;
    if (light.shape !== undefined) state.lightShape = light.shape;
    if (light.intensity !== undefined) state.lightIntensity = light.intensity;
    if (light.hardness !== undefined) state.lightHardness = light.hardness;
    if (light.color_temp !== undefined) state.lightColorTemp = light.color_temp;
  }
  function applyColorTheme(name) {
    const themes = {
      paper: { bg: '#f8f7f4', dark: false, x: '#dc2626', y: '#059669', z: '#2563eb', horizon: '#475569', fov: '#ea580c', diag: '#9333ea', stroke: '#1e293b' },
      blueprint: { bg: '#0c192c', dark: true, x: '#fb7185', y: '#34d399', z: '#38bdf8', horizon: '#fbbf24', fov: '#f97316', diag: '#c084fc', stroke: '#f8fafc' },
      neon: { bg: '#09090b', dark: true, x: '#f43f5e', y: '#a3e635', z: '#22d3ee', horizon: '#facc15', fov: '#e879f9', diag: '#818cf8', stroke: '#ffffff' },
      warm: { bg: '#f5efe6', dark: false, x: '#b45309', y: '#047857', z: '#4338ca', horizon: '#78350f', fov: '#c2410c', diag: '#7e22ce', stroke: '#292524' }
    };
    const t = themes[name];
    if (!t) return false;
    state.paperBg = t.bg; state.isDark = t.dark;
    state.colors = { x: t.x, y: t.y, z: t.z, horizon: t.horizon, fov: t.fov, diag: t.diag };
    state.strokeColor = t.stroke;
    needsRender = true;
    return true;
  }
  function setTool(tool) { state.tool = tool; }
  function selectProjection(id) {
    const p = PROJ_MAP[id];
    if (!p) return;
    state.projA = id;
    if (state.fov > p.maxFov) state.fov = p.defaultFov;
    if (id === 'rect_1pt') { state.yaw = 0; state.pitch = 0; state.roll = 0; }
    else if (id === 'rect_2pt') { state.yaw = 32; state.pitch = 0; state.roll = 0; }
    else if (id === 'rect_3pt') { state.yaw = 28; state.pitch = -24; state.roll = 0; }
    else if (id === 'axon_iso') { state.yaw = 45; state.pitch = -35; state.roll = 0; }
    needsRender = true;
  }
  function setCanvasMode(mode) {
    state.canvasMode = mode === '3d' ? '3d' : 'sphere';
    if (state.canvasMode === '3d' && PROJ_MAP[state.projA].maxFov > 180) {
      state.projA = 'rect_3pt'; state.fov = 72; state.yaw = 32; state.pitch = -24;
    }
    needsRender = true;
  }
  function applyView(view) {
    if (!view || typeof view !== 'object') return;
    const p = view.patch || {};
    if (p.projA && PROJ_MAP[p.projA]) state.projA = p.projA;
    if (p.projB && PROJ_MAP[p.projB]) state.projB = p.projB;
    if (typeof p.blendEnabled === 'boolean') state.blendEnabled = p.blendEnabled;
    if (typeof p.blendWeight === 'number') state.blendWeight = p.blendWeight;
    if (typeof p.fov === 'number') state.fov = p.fov;
    if (typeof p.yaw === 'number') state.yaw = p.yaw;
    if (typeof p.pitch === 'number') state.pitch = p.pitch;
    if (typeof p.roll === 'number') state.roll = p.roll;
    if (p.camMode === 'orbit' || p.camMode === 'free') state.camMode = p.camMode;
    if (typeof p.camDist === 'number') state.camDist = p.camDist;
    if (p.orbitTarget) state.orbitTarget = { ...state.orbitTarget, ...p.orbitTarget };
    if (p.freeCamPos) state.freeCamPos = { ...state.freeCamPos, ...p.freeCamPos };
    if (typeof p.freeCamHeightM === 'number') state.freeCamPos = { ...state.freeCamPos, y: GROUND_Y + p.freeCamHeightM / UNIT_TO_M };
    if (typeof p.clampAboveGround === 'boolean') state.clampAboveGround = p.clampAboveGround;
    needsRender = true;
  }
  function registerProjection(def) {
    if (!def || typeof def !== 'object' || !def.id || typeof def.project !== 'function') throw new Error('投影定义无效');
    if (PROJ_MAP[def.id]) {
      Object.assign(PROJ_MAP[def.id], def);
      if (def.cue) DISTORTION_CUES[def.id] = def.cue;
      return PROJ_MAP[def.id];
    }
    const item = { ...def };
    if (!item.cue) item.cue = 'custom perspective projection';
    PROJECTIONS.push(item);
    PROJ_MAP[item.id] = item;
    if (item.cue) DISTORTION_CUES[item.id] = item.cue;
    return item;
  }
  function setCatalog(newCatalog) {
    if (!newCatalog || typeof newCatalog !== 'object') return;
    catalog = newCatalog;
    POSE_LIBRARY = (catalog.poses && catalog.poses.library || []).map(p => ({...p}));
    LEGACY_SHORT_POSES = new Set((catalog.poses && catalog.poses.legacy || []).map(p => String(p.id).toLowerCase()));
    for (const k of Object.keys(LEGACY_POSE_PARAMS)) delete LEGACY_POSE_PARAMS[k];
    (catalog.poses && catalog.poses.legacy || []).forEach(p => { if (Array.isArray(p.params) && p.params.length >= 14) LEGACY_POSE_PARAMS[p.id] = p.params.slice(); });
    if (!LEGACY_POSE_PARAMS.stand) LEGACY_POSE_PARAMS.stand = [0,0,3,0,0,3,0,4,6,-12,4,6,-12,0];
    refreshProjectionCatalog(catalog);
  }
  function listProjections() { return Object.keys(PROJ_MAP).map(k => ({ id: k, name: PROJ_MAP[k].name })); }
  function listPoses() {
    return {
      legacy: [...LEGACY_SHORT_POSES],
      library: POSE_LIBRARY.map(p => ({ id: p.id, name: p.name, cat: p.cat, tag: p.tag, hipDrop: p.hipDrop }))
    };
  }
  function loadScene(spec = {}) {
    if (!spec || typeof spec !== 'object') throw new Error('spec must be an object');
    if (spec.reset !== false) resetState();
    if (spec.canvasMode === 'sphere' || spec.canvasMode === '3d') state.canvasMode = spec.canvasMode;
    if (spec.projA && PROJ_MAP[spec.projA]) state.projA = spec.projA;
    if (spec.projB && PROJ_MAP[spec.projB]) state.projB = spec.projB;
    if (typeof spec.blendEnabled === 'boolean') state.blendEnabled = spec.blendEnabled;
    if (typeof spec.blendWeight === 'number') state.blendWeight = spec.blendWeight;
    if (typeof spec.fov === 'number') state.fov = spec.fov;
    if (typeof spec.yaw === 'number') state.yaw = spec.yaw;
    if (typeof spec.pitch === 'number') state.pitch = spec.pitch;
    if (typeof spec.roll === 'number') state.roll = spec.roll;
    if (spec.camMode) state.camMode = spec.camMode;
    if (typeof spec.camDist === 'number') state.camDist = spec.camDist;
    if (spec.orbitTarget) state.orbitTarget = { ...state.orbitTarget, ...spec.orbitTarget };
    if (spec.freeCamPos) state.freeCamPos = { ...state.freeCamPos, ...spec.freeCamPos };
    if (typeof spec.clampAboveGround === 'boolean') state.clampAboveGround = spec.clampAboveGround;
    if (typeof spec.lightClockDeg === 'number') state.lightClockDeg = spec.lightClockDeg;
    if (typeof spec.lightElevDeg === 'number') state.lightElevDeg = spec.lightElevDeg;
    if (typeof spec.lightShape === 'string') state.lightShape = spec.lightShape;
    if (typeof spec.lightIntensity === 'string') state.lightIntensity = spec.lightIntensity;
    if (typeof spec.lightHardness === 'string') state.lightHardness = spec.lightHardness;
    if (typeof spec.lightColorTemp === 'string') state.lightColorTemp = spec.lightColorTemp;
    if (spec.light && typeof spec.light === 'object') {
      if (typeof spec.light.clockDeg === 'number') state.lightClockDeg = spec.light.clockDeg;
      if (typeof spec.light.elevDeg === 'number') state.lightElevDeg = spec.light.elevDeg;
      if (typeof spec.light.elevation_deg === 'number') state.lightElevDeg = spec.light.elevation_deg;
      if (typeof spec.light.shape === 'string') state.lightShape = spec.light.shape;
      if (typeof spec.light.intensity === 'string') state.lightIntensity = spec.light.intensity;
      if (typeof spec.light.hardness === 'string') state.lightHardness = spec.light.hardness;
      if (typeof spec.light.color_temp === 'string') state.lightColorTemp = spec.light.color_temp;
      if (typeof spec.light.colorTemp === 'string') state.lightColorTemp = spec.light.colorTemp;
    }
    if (spec.show) state.show = { ...state.show, ...spec.show };
    if (Array.isArray(spec.objects)) {
      state.sceneObjects = [];
      state.selectedObjectId = null;
      state.selectedObjectIds = [];
      state.nextObjUid = 1;
      const reserved = new Set(spec.objects.map(o => o && o.id).filter(Boolean));
      state._reservedIds = reserved;
      const pendingStacks = [];
      spec.objects.forEach(o => {
        o = o || {};
        const obj = createSceneObject(o.type || 'box', o);
        if (o.stackOn || o._stackOn) {
          obj._stackOn = o.stackOn || o._stackOn;
          pendingStacks.push({ obj, raw: o });
        } else {
          const isAirbornePose = typeof obj.hipDropOverride === 'number' && obj.hipDropOverride > 0.05;
          const shouldSnap = o.snapGround === true || (o.snapGround !== false && (o.type === 'human') && o.y === undefined && !isAirbornePose);
          if (shouldSnap) snapObjectToGround(obj);
        }
        state.sceneObjects.push(obj);
      });
      state._reservedIds = null;
      const pendingIds = new Set(pendingStacks.map(p => p.obj.id));
      const remaining = [...pendingStacks];
      for (let pass = 0; pass <= pendingStacks.length && remaining.length; pass++) {
        let progressed = false;
        for (let idx = remaining.length - 1; idx >= 0; idx--) {
          const { obj, raw } = remaining[idx];
          const target = state.sceneObjects.find(t => t.name === (raw.stackOn || raw._stackOn) || t.id === (raw.stackOn || raw._stackOn));
          if (target && pendingIds.has(target.id) && pass < pendingStacks.length) continue;
          if (!target) {
            if (raw.snapGround !== false && raw.type === 'human' && raw.y === undefined) snapObjectToGround(obj);
          } else {
            if (raw.x === undefined) obj.x = target.x;
            if (raw.z === undefined) obj.z = target.z;
            const baseTopY = getObjectWorldYBounds(target).maxY;
            const objMinY = getObjectWorldYBounds(obj).minY;
            if (Number.isFinite(baseTopY) && Number.isFinite(objMinY)) {
              obj.y = Number((obj.y + (baseTopY - objMinY) + (raw.stackOffsetY || 0)).toFixed(3));
            }
          }
          pendingIds.delete(obj.id);
          remaining.splice(idx, 1);
          progressed = true;
        }
        if (!progressed && remaining.length && pass < pendingStacks.length - 1) continue;
      }
      updateNextUid();
    }
    if (Array.isArray(spec.layout2dBoxes)) state.layout2dBoxes = spec.layout2dBoxes;
    if (spec.lookAt !== undefined && spec.lookAt !== null) {
      let tgt = null;
      if (typeof spec.lookAt === 'string') {
        const [refName, subPart] = spec.lookAt.split(':');
        const tObj = state.sceneObjects.find(o => o.name === refName || o.id === refName);
        if (tObj) {
          const bnd = getObjectWorldYBounds(tObj);
          const hRatio = subPart === 'head' ? 0.88 : (subPart === 'feet' ? 0.08 : (tObj.type === 'human' ? 0.65 : 0.5));
          const ty = Number.isFinite(bnd.minY) ? (bnd.minY + (bnd.maxY - bnd.minY) * hRatio) : tObj.y;
          tgt = { x: tObj.x, y: ty, z: tObj.z };
        }
      } else if (Array.isArray(spec.lookAt) && spec.lookAt.length >= 3) {
        tgt = { x: Number(spec.lookAt[0]) || 0, y: Number(spec.lookAt[1]) || 0, z: Number(spec.lookAt[2]) || 0 };
      } else if (typeof spec.lookAt === 'object') {
        tgt = { x: Number(spec.lookAt.x) || 0, y: Number(spec.lookAt.y) || 0, z: Number(spec.lookAt.z) || 0 };
      }
      if (tgt) {
        if (Array.isArray(spec.lookAtOffset) && spec.lookAtOffset.length >= 3) {
          tgt.x += Number(spec.lookAtOffset[0]) || 0;
          tgt.y += Number(spec.lookAtOffset[1]) || 0;
          tgt.z += Number(spec.lookAtOffset[2]) || 0;
        }
        if (state.camMode === 'free') {
          const camPos = getCameraPosition(getCameraBasis(state.yaw, state.pitch, state.roll));
          const dx = tgt.x - camPos.x, dy = tgt.y - camPos.y, dz = tgt.z - camPos.z;
          const horiz = Math.hypot(dx, dz);
          if (horiz > 1e-5 || Math.abs(dy) > 1e-5) {
            state.yaw = Math.atan2(dx, dz) * RAD;
            state.pitch = clamp(Math.atan2(dy, horiz) * RAD, -89, 89);
          }
        } else {
          state.orbitTarget = { x: tgt.x, y: tgt.y, z: tgt.z };
        }
      }
    }
    needsRender = true;
    return getState();
  }
  function loadProject(data) {
    if (!data || typeof data !== 'object') throw new Error('project must be an object');
    const scene = (data.scene && typeof data.scene === 'object') ? data.scene : data;
    resetState();
    const scalar = ['canvasMode','projA','projB','blendEnabled','blendWeight','fov','yaw','pitch','roll','camMode','camDist','clampAboveGround','paperBg','isDark','gridDensity','gridOpacity','gridWidth','cubeOpacity','cropRatio','mossRes','strokeColor','brushSize','activePlane','planeOffset','showBboxOverlay','mirrorPose','gizmoMode','selectedJointKey','scenePreset','refOpacity','poseStudioOpen'];
    scalar.forEach(k => { if (scene[k] !== undefined) state[k] = scene[k]; });
    if (scene.orbitTarget) state.orbitTarget = { ...state.orbitTarget, ...scene.orbitTarget };
    if (scene.freeCamPos) state.freeCamPos = { ...state.freeCamPos, ...scene.freeCamPos };
    if (scene.light) applyLightObject(scene.light);
    ['lightClockDeg','lightElevDeg','lightShape','lightIntensity','lightHardness','lightColorTemp'].forEach(k => { if (scene[k] !== undefined) state[k] = scene[k]; });
    if (scene.show) state.show = { ...state.show, ...scene.show };
    if (scene.colors) state.colors = { ...state.colors, ...scene.colors };
    if (Array.isArray(scene.layout2dBoxes)) state.layout2dBoxes = scene.layout2dBoxes;
    if (Array.isArray(scene.customPoses)) state.customPoses = scene.customPoses;
    if (Array.isArray(scene.sphereStrokes)) state.sphereStrokes = scene.sphereStrokes;
    if (Array.isArray(scene.strokes3D)) state.strokes3D = scene.strokes3D;
    if (Array.isArray(scene.objects)) {
      state.sceneObjects = [];
      state.nextObjUid = 1;
      const reserved = new Set(scene.objects.map(o => o && o.id).filter(Boolean));
      state._reservedIds = reserved;
      scene.objects.forEach(raw => {
        raw = raw || {};
        const type = raw.type || 'box';
        const o = createSceneObject(type, { ...raw });
        ['name','x','y','z','sx','sy','sz','rotX','rotY','rotZ','scale','height_cm','thickness','snapGround','stackOffsetY','id'].forEach(k => { if (raw[k] !== undefined) o[k] = raw[k]; });
        if (raw.joints) o.joints = { ...defaultJoints(), ...raw.joints };
        if (raw.pose !== undefined) o.pose = raw.pose;
        if (raw.poseLabel !== undefined) o.poseLabel = raw.poseLabel; else delete o.poseLabel;
        if (raw.hipDropOverride !== undefined) o.hipDropOverride = raw.hipDropOverride; else delete o.hipDropOverride;
        const st = raw.stackOn || raw._stackOn;
        if (st) o._stackOn = st; else delete o._stackOn;
        state.sceneObjects.push(o);
      });
      state._reservedIds = null;
      updateNextUid();
    }
    if (Array.isArray(scene.selectedObjectIds)) {
      const existing = new Set(state.sceneObjects.map(o => o.id));
      state.selectedObjectIds = scene.selectedObjectIds.filter(id => existing.has(id));
    }
    if (scene.selectedObjectId !== undefined) {
      if (scene.selectedObjectId && state.sceneObjects.some(o => o.id === scene.selectedObjectId)) {
        state.selectedObjectId = scene.selectedObjectId;
        if (!state.selectedObjectIds.includes(state.selectedObjectId)) state.selectedObjectIds = [state.selectedObjectId];
      } else {
        state.selectedObjectId = state.selectedObjectIds[state.selectedObjectIds.length - 1] || null;
      }
    }
    needsRender = true;
    return getState();
  }
  function serializeScene() {
    const scene = {
      canvasMode: state.canvasMode, projA: state.projA, projB: state.projB,
      blendEnabled: state.blendEnabled, blendWeight: state.blendWeight,
      fov: state.fov, yaw: state.yaw, pitch: state.pitch, roll: state.roll,
      camMode: state.camMode, camDist: state.camDist,
      orbitTarget: { ...state.orbitTarget }, freeCamPos: { ...state.freeCamPos },
      clampAboveGround: state.clampAboveGround,
      light: { clockDeg: state.lightClockDeg, elevDeg: state.lightElevDeg, shape: state.lightShape, intensity: state.lightIntensity, hardness: state.lightHardness, color_temp: state.lightColorTemp },
      paperBg: state.paperBg, isDark: state.isDark, colors: { ...state.colors }, show: { ...state.show },
      gridDensity: state.gridDensity, gridOpacity: state.gridOpacity, gridWidth: state.gridWidth,
      cubeOpacity: state.cubeOpacity, cropRatio: state.cropRatio, mossRes: state.mossRes,
      strokeColor: state.strokeColor, brushSize: state.brushSize,
      activePlane: state.activePlane, planeOffset: state.planeOffset,
      layout2dBoxes: state.layout2dBoxes.map(b => ({ ...b })),
      showBboxOverlay: state.showBboxOverlay, mirrorPose: state.mirrorPose, gizmoMode: state.gizmoMode,
      selectedJointKey: state.selectedJointKey, scenePreset: state.scenePreset,
      refOpacity: state.refOpacity, poseStudioOpen: !!state.poseStudioOpen,
      selectedObjectId: state.selectedObjectId,
      selectedObjectIds: state.selectedObjectIds.filter(id => state.sceneObjects.some(o => o.id === id)),
      customPoses: state.customPoses.map(p => ({ ...p, j: { ...(p.j || {}) } })),
      sphereStrokes: state.sphereStrokes.map(s => ({ ...s, points: s.points.map(p => ({ ...p })) })),
      strokes3D: state.strokes3D.map(s => ({ ...s, points: s.points.map(p => ({ ...p })) })),
      objects: state.sceneObjects.map(o => { const { _stackOn, ...rest } = o; return { ...rest, ...(_stackOn ? { stackOn: _stackOn } : {}) }; })
    };
    return scene;
  }
  function serializeProject(name) {
    return { schema_version: 4, name: name || '未命名工程', scene: serializeScene() };
  }
  function exportSVG(opts = {}) {
    const o = Object.assign({ width: 1920, height: 1080, transparent: false, grid: true, strokes: true }, opts);
    const W = o.width, H = o.height;
    const cx0 = W * 0.5, cy0 = H * 0.5;
    const scale = getScaleFactor(W, H);
    const basis = getCameraBasis(state.yaw, state.pitch, state.roll);
    const maxJump = Math.min(W, H) * 0.25;
    const paths = [];
    const addCurve = (uVec, vVec, color, width, opacity) => {
      let d = '', prev = null;
      for (let i = 0; i <= 96; i++) {
        const a = (i / 96) * Math.PI * 2;
        const pt = projectWorldDirToScreen(
          uVec.x * Math.cos(a) + vVec.x * Math.sin(a),
          uVec.y * Math.cos(a) + vVec.y * Math.sin(a),
          uVec.z * Math.cos(a) + vVec.z * Math.sin(a), basis, cx0, cy0, scale);
        if (!pt || Math.abs(pt.x - cx0) > W * 2 || Math.abs(pt.y - cy0) > H * 2) { prev = null; continue; }
        if (prev && prev.hemi === pt.hemi && Math.hypot(pt.x - prev.x, pt.y - prev.y) < maxJump) d += `L${pt.x.toFixed(1)},${pt.y.toFixed(1)} `;
        else d += `M${pt.x.toFixed(1)},${pt.y.toFixed(1)} `;
        prev = pt;
      }
      if (d) paths.push(`<path d="${d.trim()}" fill="none" stroke="${color}" stroke-width="${width.toFixed(2)}" stroke-opacity="${opacity.toFixed(2)}" />`);
    };
    if (o.grid) {
      const N = state.gridDensity, lw = state.gridWidth * (W / 1200);
      if (state.show.x) for (let i = 0; i < N; i++) addCurve({ x: 1, y: 0, z: 0 }, { x: 0, y: Math.cos(i / N * Math.PI), z: Math.sin(i / N * Math.PI) }, state.colors.x, lw, state.gridOpacity);
      if (state.show.y) for (let i = 0; i < N; i++) addCurve({ x: 0, y: 1, z: 0 }, { x: Math.cos(i / N * Math.PI), y: 0, z: Math.sin(i / N * Math.PI) }, state.colors.y, lw, state.gridOpacity);
      if (state.show.z) for (let i = 0; i < N; i++) addCurve({ x: 0, y: 0, z: 1 }, { x: Math.cos(i / N * Math.PI), y: Math.sin(i / N * Math.PI), z: 0 }, state.colors.z, lw, state.gridOpacity);
      if (state.show.horizon) addCurve({ x: 1, y: 0, z: 0 }, { x: 0, y: 0, z: 1 }, state.colors.horizon, lw * 2, 0.9);
    }
    if (o.strokes) {
      state.sphereStrokes.forEach(st => {
        let d = '', prev = null;
        st.points.forEach(pt => {
          const s = projectWorldDirToScreen(pt.x, pt.y, pt.z, basis, cx0, cy0, scale);
          if (!s) { prev = null; return; }
          if (prev && prev.hemi === s.hemi && Math.hypot(s.x - prev.x, s.y - prev.y) < maxJump) d += `L${s.x.toFixed(1)},${s.y.toFixed(1)} `;
          else d += `M${s.x.toFixed(1)},${s.y.toFixed(1)} `;
          prev = s;
        });
        if (d) paths.push(`<path d="${d.trim()}" fill="none" stroke="${st.color}" stroke-width="${(st.width * W / 1200).toFixed(2)}" stroke-linecap="round" stroke-linejoin="round" />`);
      });
    }
    const bgRect = o.transparent ? '' : `<rect width="${W}" height="${H}" fill="${state.paperBg}" />`;
    return `<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">${bgRect}\n${paths.join('\n')}\n</svg>`;
  }
  function buildAiCameraPrompt() {
    const pA = PROJ_MAP[state.projA];
    const eqMm = state.fov >= 175 ? 'ultra-wide circular fisheye lens' : `${Math.max(6, Math.round(18 / Math.tan((state.fov * 0.5) * DEG)))}mm lens`;
    const angleDesc = state.pitch > 18 ? "dramatic low-angle worm's-eye view" : (state.pitch < -18 ? "high-angle bird's-eye view" : 'eye-level camera shot');
    const tiltDesc = Math.abs(state.roll) > 8 ? `, Dutch angle tilted ${Math.round(state.roll)} degrees` : '';
    const humans = state.sceneObjects.filter(o => o.type === 'human');
    const boxes = state.sceneObjects.filter(o => o.type === 'box');
    const poseMap = { stand: 'standing', walk: 'walking', run: 'running', sit: 'sitting', wave: 'waving' };
    const humanDesc = humans.length ? `${humans.length} human figure(s) (${humans.map(h => poseMap[h.pose] || 'standing').join(', ')})` : 'no human figures';
    const boxDesc = boxes.length ? `with ${boxes.length} architectural/geometric structures` : '';
    return `[Camera & Perspective Reference] Projection: ${pA.name}, FOV ${state.fov}° (${eqMm}), ${angleDesc}${tiltDesc}, camera yaw ${Math.round(state.yaw)}° / pitch ${Math.round(state.pitch)}°. Scene composition: ${humanDesc} ${boxDesc}. Follow the exact spatial perspective and proportions shown in the reference map.`;
  }
  function compileLayout(width, height) { return compileMossLayout(width, height); }
  function compile(width, height) { return compileMossWithDiagnostics(width, height); }
  function renderDataURL(opts = {}) {
    const w = opts.width || 1280, h = opts.height || 896;
    if (!engine._offCanvas) engine._offCanvas = makeCanvas();
    const off = engine._offCanvas;
    if (off.width !== w) off.width = w;
    if (off.height !== h) off.height = h;
    const g = off.getContext('2d');
    renderToContext(g, w, h, {
      renderMode: opts.renderMode || 'standard', transparent: Boolean(opts.transparent),
      grid: opts.grid !== undefined ? opts.grid : true,
      fov: opts.fov !== undefined ? opts.fov : false,
      cubes: opts.cubes !== undefined ? opts.cubes : true,
      strokes: opts.strokes !== undefined ? opts.strokes : false,
      bboxOverlay: opts.bboxOverlay !== undefined ? opts.bboxOverlay : true,
      precompiled: opts.precompiled || null, isExport: true
    });
    return off.toDataURL('image/png');
  }
  function runShot(spec = {}, w = 1280, h = 896, passOptsList = [], makeCanvasOverride) {
    if (makeCanvasOverride) { engine._makeCanvas = makeCanvasOverride; engine._offCanvas = null; }
    loadScene(spec);
    needsRender = false;
    const compiled = compileMossWithDiagnostics(w, h);
    const renders = {};
    for (let i = 0; i < passOptsList.length; i++) {
      const po = passOptsList[i];
      const m = po.renderMode || 'standard';
      renders[m] = renderDataURL({ ...po, width: w, height: h, precompiled: m === 'standard' ? compiled : null });
    }
    return { compiled, renders };
  }
  function deleteObject(id) {
    if (!id) return;
    state.sceneObjects = state.sceneObjects.filter(o => o.id !== id);
    state.selectedObjectIds = state.selectedObjectIds.filter(x => x !== id);
    if (state.selectedObjectId === id) state.selectedObjectId = state.selectedObjectIds[state.selectedObjectIds.length - 1] || null;
    needsRender = true;
  }
  function duplicateObject(id) {
    const sel = state.sceneObjects.find(o => o.id === (id || state.selectedObjectId));
    if (!sel) return null;
    const copy = createSceneObject(sel.type, { ...sel, id: undefined, name: undefined, x: sel.x + 1.0, z: sel.z + 0.5 });
    state.sceneObjects.push(copy);
    state.selectedObjectId = copy.id;
    state.selectedObjectIds = [copy.id];
    updateNextUid();
    needsRender = true;
    return copy;
  }
  function undoScene() {
    if (!state.sceneUndoStack.length) return false;
    state.sceneRedoStack.push(JSON.stringify(state.sceneObjects));
    const snap = state.sceneUndoStack.pop();
    state.sceneObjects = JSON.parse(snap);
    updateNextUid();
    needsRender = true;
    return true;
  }
  function redoScene() {
    if (!state.sceneRedoStack.length) return false;
    state.sceneUndoStack.push(JSON.stringify(state.sceneObjects));
    state.sceneObjects = JSON.parse(state.sceneRedoStack.pop());
    updateNextUid();
    needsRender = true;
    return true;
  }
  function undoStrokes() {
    if (!state.redoStack.length) return false;
    const last = state.sphereStrokes.length ? [state.sphereStrokes, state.sphereStrokes.pop()] : null;
    return false;
  }
  function makeCanvas() {
    if (engine._makeCanvas) return engine._makeCanvas();
    return document.createElement('canvas');
  }

  function hitTestSceneObject(sx, sy) {
    if (!state.show.cubes) return null;
    for (let i = lastRenderedFaces.length - 1; i >= 0; i--) {
      if (pointInPoly(sx, sy, lastRenderedFaces[i].poly)) return lastRenderedFaces[i].objId;
    }
    return null;
  }
  function intersectScreenAtY(sx, sy, targetY, basis, cx0, cy0, scale) {
    const prevPlane = state.activePlane, prevOff = state.planeOffset;
    state.activePlane = 'xz'; state.planeOffset = targetY;
    const hit = screenTo3DPlanePoint(sx, sy, basis, cx0, cy0, scale);
    state.activePlane = prevPlane; state.planeOffset = prevOff;
    return hit;
  }
  const ui = {
    get lastRenderedFaces() { return lastRenderedFaces; },
    get lastCompassHits() { return lastCompassHits; },
    get lastGizmoGeometry() { return lastGizmoGeometry; }, set lastGizmoGeometry(v) { lastGizmoGeometry = v; },
    get lastJointHandles() { return lastJointHandles; }, set lastJointHandles(v) { lastJointHandles = v; },
    get hoveredGizmoAxis() { return hoveredGizmoAxis; }, set hoveredGizmoAxis(v) { hoveredGizmoAxis = v; },
    get activeGizmoAxis() { return activeGizmoAxis; }, set activeGizmoAxis(v) { activeGizmoAxis = v; },
    get gizmoDeltaLabel() { return gizmoDeltaLabel; }, set gizmoDeltaLabel(v) { gizmoDeltaLabel = v; },
    get lastJointGizmo() { return lastJointGizmo; }, set lastJointGizmo(v) { lastJointGizmo = v; },
    get hoveredJointRing() { return hoveredJointRing; }, set hoveredJointRing(v) { hoveredJointRing = v; },
    get activeJointRing() { return activeJointRing; }, set activeJointRing(v) { activeJointRing = v; },
    get jointDeltaLabel() { return jointDeltaLabel; }, set jointDeltaLabel(v) { jointDeltaLabel = v; }
  };
  const engine = {
    state, ui,
    get catalog() { return catalog; },
    get needsRender() { return needsRender; }, set needsRender(v) { needsRender = Boolean(v); },
    requestRender, getState, resetState, getCatalog: () => catalog, setCatalog,
    loadScene, loadProject, serializeScene, serializeProject,
    applyColorTheme, setTool, selectProjection, setCanvasMode, applyView, registerProjection,
    listProjections, listPoses, getLightInfo, sampleProjection: (id, x, y, z) => { const p = PROJ_MAP[id]; return p ? p.project(x, y, z) : null; },
    compile, compileLayout, render: renderToContext, renderDataURL, runShot, exportSVG, buildAiCameraPrompt,
    deleteObject, duplicateObject, undoScene, redoScene,
    _setMakeCanvas(fn) { engine._makeCanvas = fn; engine._offCanvas = null; },
    getCameraBasis, getCameraPosition, worldToCam, camToWorld, projectWorldPointToScreen, projectWorldDirToScreen,
    projectCamDir, unprojectScreenToCamDir, screenTo3DPlanePoint, intersectRayPlane, intersectScreenAtY,
    getScaleFactor, getActiveFrameRect, getSceneBoxes, buildHumanMannequin, buildHollowFrame, buildOrientedBox,
    getObjectWorldYBounds, snapObjectToGround, snapSelectedOntoBase, createSceneObject, allocObjId, updateNextUid,
    loadScenePreset, pushSceneUndo, hitTestSceneObject, pointInPoly, eraseNear, eraseNearStub: null,
    normalize3, buildSphereGeodesic, build3DLine, snapPoint, defaultJoints, JOINT_CONFIG, pointInPoly,
    getSurface: () => ({ state, ui })
  };
  return engine;
  }


function createFrustumApi(engine, opts) {
  opts = opts || {};
  if (typeof opts.makeCanvas === 'function') engine._setMakeCanvas(opts.makeCanvas);
  return {
    listProjections: () => engine.listProjections(),
    listPoses: () => engine.listPoses(),
    getState: () => engine.getState(),
    resetState: () => engine.resetState(),
    loadScene: (spec = {}) => engine.loadScene(spec),
    compile: (w = 1536, h = 1024) => engine.compile(w, h),
    compileLayout: (w = 1536, h = 1024) => engine.compileLayout(w, h),
    renderDataURL: (o = {}) => engine.renderDataURL(o),
    runShot: (spec = {}, w = 1280, h = 896, list = []) => engine.runShot(spec, w, h, list),
    setCatalog: (cat) => engine.setCatalog(cat),
    applyCatalog: (cat) => engine.setCatalog(cat),
    getCatalog: () => engine.getCatalog(),
    exportSVG: (o = {}) => engine.exportSVG(o),
    buildAiCameraPrompt: () => engine.buildAiCameraPrompt(),
    serializeProject: (name) => engine.serializeProject(name),
    serializeScene: () => engine.serializeScene(),
    loadProject: (data) => engine.loadProject(data)
  };
}

  return { create, createFrustumApi };
});
