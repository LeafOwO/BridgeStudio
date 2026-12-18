(function(root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory;
  else root.PrevizProjections = factory;
})(typeof globalThis !== 'undefined' ? globalThis : this, function(DEG, RAD, clamp) {
  'use strict';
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
  return PROJECTIONS;
});
