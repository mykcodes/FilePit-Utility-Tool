/**
 * Lightweight Snell's Law Liquid Glass Optical Engine & Reactive Backdrop Canvas
 * - Computes convex rounded-rectangle refraction displacement maps via canvas SDF gradients
 * - Renders chromatic-dispersed SVG backdrop filters (<feDisplacementMap>) for Chromium
 * - Drives an interactive navy/slate/aqua wave field whose caustics react to hovered buttons & pointer motion
 */

const PALETTE = {
  abyss: "#0b132b",
  deep: "#1c2541",
  slate: "#3a506b",
  aqua: "#5bc0be",
  aquaBright: "#8cf0ee",
};

const SVG_NS = "http://www.w3.org/2000/svg";

/** Detect whether the browser supports SVG filter references inside CSS backdrop-filter. */
export function detectSvgBackdropSupport() {
  if (typeof window === "undefined") return false;
  const ua = navigator.userAgent || "";
  const isChromium =
    Boolean(window.chrome) || /Chrome|Chromium|Edg|OPR|Brave/i.test(ua);
  const supportsBackdrop =
    CSS.supports("backdrop-filter", "blur(2px)") ||
    CSS.supports("-webkit-backdrop-filter", "blur(2px)");
  return isChromium && supportsBackdrop;
}

/**
 * Generate a seamless Snell-Descartes displacement map PNG for a rounded rectangle.
 * R channel = horizontal displacement (128 neutral), G channel = vertical displacement (128 neutral).
 */
export function createSnellDisplacementMap({
  width = 240,
  height = 140,
  radius = 28,
  bevel = 22,
  refractiveIndex = 1.54,
  centerDome = 0.08,
} = {}) {
  const w = Math.max(40, Math.round(width));
  const h = Math.max(32, Math.round(height));
  const r = Math.min(Math.max(4, radius), w * 0.49, h * 0.49);
  const b = Math.min(Math.max(8, bevel), Math.min(w, h) * 0.46);

  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d", { willReadFrequently: false });
  const img = ctx.createImageData(w, h);
  const data = img.data;

  const hw = Math.max(0, w * 0.5 - r);
  const hh = Math.max(0, h * 0.5 - r);

  // Rounded-rectangle inward distance helper
  const inwardDist = (px, py) => {
    const dx = Math.max(0, Math.abs(px - w * 0.5) - hw);
    const dy = Math.max(0, Math.abs(py - h * 0.5) - hh);
    return r - Math.hypot(dx, dy);
  };

  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const idx = (y * w + x) * 4;
      const d = inwardDist(x + 0.5, y + 0.5);

      if (d <= 0) {
        data[idx] = 128;
        data[idx + 1] = 128;
        data[idx + 2] = 0;
        data[idx + 3] = 255;
        continue;
      }

      // Compute smooth inward normal via finite difference on SDF
      const gx = inwardDist(x + 1.5, y + 0.5) - inwardDist(x - 0.5, y + 0.5);
      const gy = inwardDist(x + 0.5, y + 1.5) - inwardDist(x + 0.5, y - 0.5);
      const glen = Math.hypot(gx, gy) || 1;
      const nx = gx / glen;
      const ny = gy / glen;

      let vx = 0;
      let vy = 0;

      if (d < b) {
        // Convex liquid meniscus near rim: steeper near outer lip, settling gently inward
        const u = Math.min(1, Math.max(0, d / b));
        const slope = 2.6 * Math.pow(1 - u, 1.45);
        const theta1 = Math.atan(slope);
        const sinT2 = Math.sin(theta1) / refractiveIndex;
        const theta2 = Math.asin(Math.max(-0.99, Math.min(0.99, sinT2)));
        const delta = theta1 - theta2;
        const mag = Math.min(1, Math.tan(delta) * 1.65);
        // Convex magnifying bevel: sample inward (+nx, +ny) so edge wraps interior curves cleanly without out-of-bounds clamping
        vx = nx * mag;
        vy = ny * mag;
      }

      // Subtle central convex lens polish toward element center
      const cx = (x + 0.5 - w * 0.5) / (w * 0.5);
      const cy = (y + 0.5 - h * 0.5) / (h * 0.5);
      vx += cx * centerDome;
      vy += cy * centerDome;

      data[idx] = Math.round(128 + Math.max(-1, Math.min(1, vx)) * 127);
      data[idx + 1] = Math.round(128 + Math.max(-1, Math.min(1, vy)) * 127);
      data[idx + 2] = 128;
      data[idx + 3] = 255;
    }
  }

  ctx.putImageData(img, 0, 0);
  return canvas.toDataURL("image/png");
}

class LiquidFilterRegistry {
  constructor() {
    this.supported = detectSvgBackdropSupport();
    this.filters = new Map();
    this.svg = null;
    this.defs = null;
    this.observer = null;
    if (this.supported) {
      this._ensureSvgRoot();
      document.documentElement.classList.add("lg-optics-enabled");
    }
  }

  _ensureSvgRoot() {
    if (this.svg) return;
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("id", "lg-svg-filter-bank");
    svg.setAttribute("width", "0");
    svg.setAttribute("height", "0");
    svg.setAttribute("aria-hidden", "true");
    svg.style.cssText = "position:fixed;width:0;height:0;pointer-events:none;opacity:0;";
    const defs = document.createElementNS(SVG_NS, "defs");
    svg.appendChild(defs);
    document.body.prepend(svg);
    this.svg = svg;
    this.defs = defs;
  }

  /**
   * Create or update a shared SVG displacement + chromatic dispersion filter preset.
   */
  upsertFilter(id, { width, height, radius, bevel = 20, scale = 30, blur = 1.6, chromatic = 0.14 } = {}) {
    if (!this.supported) return null;
    this._ensureSvgRoot();

    const mapUrl = createSnellDisplacementMap({ width, height, radius, bevel });
    let entry = this.filters.get(id);

    if (!entry) {
      const filter = document.createElementNS(SVG_NS, "filter");
      filter.setAttribute("id", id);
      filter.setAttribute("x", "0%");
      filter.setAttribute("y", "0%");
      filter.setAttribute("width", "100%");
      filter.setAttribute("height", "100%");
      filter.setAttribute("color-interpolation-filters", "sRGB");

      const feImage = document.createElementNS(SVG_NS, "feImage");
      feImage.setAttribute("x", "0%");
      feImage.setAttribute("y", "0%");
      feImage.setAttribute("width", "100%");
      feImage.setAttribute("height", "100%");
      feImage.setAttribute("preserveAspectRatio", "none");
      feImage.setAttribute("result", "dispMap");

      const feBlur = document.createElementNS(SVG_NS, "feGaussianBlur");
      feBlur.setAttribute("in", "SourceGraphic");
      feBlur.setAttribute("stdDeviation", String(blur));
      feBlur.setAttribute("edgeMode", "duplicate");
      feBlur.setAttribute("result", "blurredBg");

      // Red, Green, Blue channel dispersion passes for true curved edge prism fringing
      const makeChannelPass = (suffix, matrixValues) => {
        const disp = document.createElementNS(SVG_NS, "feDisplacementMap");
        disp.setAttribute("in", "blurredBg");
        disp.setAttribute("in2", "dispMap");
        disp.setAttribute("xChannelSelector", "R");
        disp.setAttribute("yChannelSelector", "G");
        disp.setAttribute("result", `disp${suffix}`);

        const mat = document.createElementNS(SVG_NS, "feColorMatrix");
        mat.setAttribute("in", `disp${suffix}`);
        mat.setAttribute("type", "matrix");
        mat.setAttribute("values", matrixValues);
        mat.setAttribute("result", `only${suffix}`);
        return { disp, mat };
      };

      const passR = makeChannelPass("R", "1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 1 0");
      const passG = makeChannelPass("G", "0 0 0 0 0  0 1 0 0 0  0 0 0 0 0  0 0 0 1 0");
      const passB = makeChannelPass("B", "0 0 0 0 0  0 0 0 0 0  0 0 1 0 0  0 0 0 1 0");

      const blendRG = document.createElementNS(SVG_NS, "feBlend");
      blendRG.setAttribute("in", "onlyR");
      blendRG.setAttribute("in2", "onlyG");
      blendRG.setAttribute("mode", "screen");
      blendRG.setAttribute("result", "rg");

      const blendRGB = document.createElementNS(SVG_NS, "feBlend");
      blendRGB.setAttribute("in", "rg");
      blendRGB.setAttribute("in2", "onlyB");
      blendRGB.setAttribute("mode", "screen");
      blendRGB.setAttribute("result", "recombined");

      const saturate = document.createElementNS(SVG_NS, "feColorMatrix");
      saturate.setAttribute("in", "recombined");
      saturate.setAttribute("type", "saturate");
      saturate.setAttribute("values", "1.32");

      filter.append(
        feImage,
        feBlur,
        passR.disp,
        passR.mat,
        passG.disp,
        passG.mat,
        passB.disp,
        passB.mat,
        blendRG,
        blendRGB,
        saturate
      );
      this.defs.appendChild(filter);
      entry = { filter, feImage, feBlur, dispR: passR.disp, dispG: passG.disp, dispB: passB.disp, chromatic };
      this.filters.set(id, entry);
    }

    entry.chromatic = chromatic;
    entry.feImage.setAttribute("href", mapUrl);
    this.setFilterScale(id, scale);
    return id;
  }

  setFilterScale(id, baseScale) {
    const entry = this.filters.get(id);
    if (!entry) return;
    const c = entry.chromatic || 0.14;
    entry.dispR.setAttribute("scale", (baseScale * (1 + c)).toFixed(2));
    entry.dispG.setAttribute("scale", baseScale.toFixed(2));
    entry.dispB.setAttribute("scale", (baseScale * (1 - c)).toFixed(2));
  }
}

/**
 * Animated Oceanic Liquid Glass Backdrop Canvas (#0b132b, #1c2541, #3a506b, #5bc0be)
 * Features crisp high-contrast sweeping luminous ribbons + subtle geometric wave grid
 * that visibly refract through every glass surface and react dynamically to hovered buttons!
 */
class ReactiveLiquidCanvas {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d", { alpha: false });
    this.width = 1280;
    this.height = 800;
    this.dpr = 1;
    this.time = 0;
    this.running = true;

    this.pointer = { x: 0.5, y: 0.45, tx: 0.5, ty: 0.45, active: 0 };
    this.hoverAnchor = { x: 0.5, y: 0.45, radius: 0.12, intensity: 0, target: 0 };
    this.ripples = [];
    this.dragEnergy = 0;
    this.targetDragEnergy = 0;

    this._onResize = this._resize.bind(this);
    window.addEventListener("resize", this._onResize, { passive: true });
    this._resize();
    this._raf = requestAnimationFrame((ts) => this._loop(ts));
  }

  _resize() {
    this.dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    this.width = Math.max(320, window.innerWidth);
    this.height = Math.max(320, window.innerHeight);
    this.canvas.width = Math.round(this.width * this.dpr);
    this.canvas.height = Math.round(this.height * this.dpr);
    this.ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
  }

  setPointer(nx, ny) {
    this.pointer.tx = Math.max(0, Math.min(1, nx));
    this.pointer.ty = Math.max(0, Math.min(1, ny));
    this.pointer.active = 1;
  }

  setHoveredRect(rect) {
    if (!rect || rect.width === 0) {
      this.hoverAnchor.target = 0;
      return;
    }
    this.hoverAnchor.x = (rect.left + rect.width * 0.5) / this.width;
    this.hoverAnchor.y = (rect.top + rect.height * 0.5) / this.height;
    this.hoverAnchor.radius = Math.max(90, Math.max(rect.width, rect.height) * 0.85);
    this.hoverAnchor.target = 1;
  }

  triggerRipple(clientX, clientY, boost = 1) {
    this.ripples.push({
      x: clientX,
      y: clientY,
      r: 10,
      maxR: Math.max(240, Math.min(this.width, this.height) * 0.42),
      alpha: 0.48 * boost,
    });
    if (this.ripples.length > 6) this.ripples.shift();
  }

  setDragEnergy(active) {
    this.targetDragEnergy = active ? 1 : 0;
  }

  _loop(ts) {
    if (!this.running) return;
    this.time = ts * 0.00042;

    // Smooth inertia interpolation for reactive light feel
    this.pointer.x += (this.pointer.tx - this.pointer.x) * 0.08;
    this.pointer.y += (this.pointer.ty - this.pointer.y) * 0.08;
    this.hoverAnchor.intensity += (this.hoverAnchor.target - this.hoverAnchor.intensity) * 0.1;
    this.dragEnergy += (this.targetDragEnergy - this.dragEnergy) * 0.12;

    this._render();
    this._raf = requestAnimationFrame((nextTs) => this._loop(nextTs));
  }

  _render() {
    const ctx = this.ctx;
    const w = this.width;
    const h = this.height;
    const t = this.time;
    const px = this.pointer.x * w;
    const py = this.pointer.y * h;

    // 1. Base midnight gradient (#0b132b -> #1c2541)
    const baseGrad = ctx.createLinearGradient(0, 0, w * 0.35, h);
    baseGrad.addColorStop(0, PALETTE.abyss);
    baseGrad.addColorStop(0.55, "#101b37");
    baseGrad.addColorStop(1, PALETTE.deep);
    ctx.fillStyle = baseGrad;
    ctx.fillRect(0, 0, w, h);

    // 2. Sculpted overlapping slate/aqua liquid forms (giving high-contrast curves behind pills/cards)
    ctx.save();
    for (let layer = 0; layer < 3; layer++) {
      const phase = t * (0.9 + layer * 0.35) + layer * 2.1;
      const pullX = (px - w * 0.5) * (0.04 + layer * 0.025);
      const pullY = (py - h * 0.5) * (0.03 + layer * 0.02);
      const baseY = h * (0.28 + layer * 0.24) + pullY;

      ctx.beginPath();
      ctx.moveTo(0, h);
      ctx.lineTo(0, baseY);

      const steps = 6;
      for (let i = 0; i <= steps; i++) {
        const sx = (w / steps) * i;
        const warpDist = Math.hypot(sx - px, baseY - py);
        const pointerWarp = Math.exp(-warpDist / 340) * ((py - baseY) * 0.24);
        const sy =
          baseY +
          Math.sin(phase + i * 0.85) * (58 + layer * 18) +
          Math.cos(phase * 0.7 - i * 0.6) * 28 +
          pointerWarp +
          pullX * 0.06;
        ctx.lineTo(sx, sy);
      }

      ctx.lineTo(w, h);
      ctx.closePath();

      const waveGrad = ctx.createLinearGradient(0, baseY - 120, w, h);
      if (layer === 0) {
        waveGrad.addColorStop(0, "rgba(28, 37, 65, 0.78)");
        waveGrad.addColorStop(1, "rgba(11, 19, 43, 0.92)");
      } else if (layer === 1) {
        waveGrad.addColorStop(0, "rgba(58, 80, 107, 0.42)");
        waveGrad.addColorStop(0.45, "rgba(28, 37, 65, 0.68)");
        waveGrad.addColorStop(1, "rgba(11, 19, 43, 0.88)");
      } else {
        waveGrad.addColorStop(0, "rgba(91, 192, 190, 0.16)");
        waveGrad.addColorStop(0.28, "rgba(58, 80, 107, 0.34)");
        waveGrad.addColorStop(1, "rgba(11, 19, 43, 0.95)");
      }
      ctx.fillStyle = waveGrad;
      ctx.fill();

      // Crisp specular crest line along each liquid layer so refraction visibly bends sharp edges
      ctx.beginPath();
      for (let i = 0; i <= 40; i++) {
        const ratio = i / 40;
        const sx = ratio * w;
        const warpDist = Math.hypot(sx - px, baseY - py);
        const pointerWarp = Math.exp(-warpDist / 340) * ((py - baseY) * 0.24);
        const sy =
          baseY +
          Math.sin(phase + ratio * steps * 0.85) * (58 + layer * 18) +
          Math.cos(phase * 0.7 - ratio * steps * 0.6) * 28 +
          pointerWarp +
          pullX * 0.06;
        if (i === 0) ctx.moveTo(sx, sy);
        else ctx.lineTo(sx, sy);
      }
      ctx.strokeStyle =
        layer === 2
          ? `rgba(91, 192, 190, ${0.42 + this.dragEnergy * 0.25})`
          : "rgba(140, 240, 238, 0.14)";
      ctx.lineWidth = layer === 2 ? 2.0 : 1.2;
      ctx.stroke();
    }

    // 3. Diagonal Luminous Sculptural Sweep (inspired by Image 4 high-contrast background edge)
    const sweepCenterX = w * 0.56 + Math.sin(t * 0.55) * w * 0.08 + (px - w * 0.5) * 0.05;
    const sweepCenterY = h * 0.42 + Math.cos(t * 0.48) * h * 0.06 + (py - h * 0.5) * 0.05;
    const orb1 = ctx.createRadialGradient(
      sweepCenterX,
      sweepCenterY,
      10,
      sweepCenterX,
      sweepCenterY,
      Math.max(w, h) * 0.44
    );
    orb1.addColorStop(0, "rgba(91, 192, 190, 0.34)");
    orb1.addColorStop(0.32, "rgba(58, 80, 107, 0.26)");
    orb1.addColorStop(0.7, "rgba(28, 37, 65, 0.08)");
    orb1.addColorStop(1, "rgba(11, 19, 43, 0)");
    ctx.fillStyle = orb1;
    ctx.fillRect(0, 0, w, h);

    // Secondary crisp geometric ring arc behind stage card (makes edge refraction unmistakably visible)
    ctx.beginPath();
    ctx.arc(w * 0.5 + (px - w * 0.5) * 0.025, h * 0.52 + (py - h * 0.5) * 0.025, Math.min(w, h) * 0.34, 0, Math.PI * 2);
    ctx.strokeStyle = `rgba(91, 192, 190, ${0.13 + this.dragEnergy * 0.22})`;
    ctx.lineWidth = 1.4;
    ctx.stroke();

    // 4. Button-Reactive Subsurface Caustic Light Node (follows hovered Liquid Glass button!)
    if (this.hoverAnchor.intensity > 0.01) {
      const hx = this.hoverAnchor.x * w;
      const hy = this.hoverAnchor.y * h;
      const hr = this.hoverAnchor.radius * (1.25 + this.hoverAnchor.intensity * 0.35);
      const hoverGrad = ctx.createRadialGradient(hx, hy, 4, hx, hy, hr);
      hoverGrad.addColorStop(0, `rgba(140, 240, 238, ${0.34 * this.hoverAnchor.intensity})`);
      hoverGrad.addColorStop(0.45, `rgba(91, 192, 190, ${0.22 * this.hoverAnchor.intensity})`);
      hoverGrad.addColorStop(1, "rgba(91, 192, 190, 0)");
      ctx.fillStyle = hoverGrad;
      ctx.fillRect(0, 0, w, h);
    }

    // 5. Pointer luminous lens halo
    if (this.pointer.active) {
      const pGrad = ctx.createRadialGradient(px, py, 2, px, py, 210);
      pGrad.addColorStop(0, "rgba(140, 240, 238, 0.14)");
      pGrad.addColorStop(0.5, "rgba(91, 192, 190, 0.05)");
      pGrad.addColorStop(1, "rgba(11, 19, 43, 0)");
      ctx.fillStyle = pGrad;
      ctx.fillRect(0, 0, w, h);
    }

    // 6. Click/upload pressure ripples
    for (let i = this.ripples.length - 1; i >= 0; i--) {
      const rip = this.ripples[i];
      rip.r += (rip.maxR - rip.r) * 0.075 + 2.2;
      rip.alpha *= 0.945;
      if (rip.alpha < 0.015 || rip.r >= rip.maxR) {
        this.ripples.splice(i, 1);
        continue;
      }
      ctx.beginPath();
      ctx.arc(rip.x, rip.y, rip.r, 0, Math.PI * 2);
      ctx.strokeStyle = `rgba(140, 240, 238, ${rip.alpha})`;
      ctx.lineWidth = 1.8;
      ctx.stroke();
    }

    ctx.restore();
  }
}

export class LiquidGlassSystem {
  constructor(canvasElement) {
    this.registry = new LiquidFilterRegistry();
    this.backdrop = new ReactiveLiquidCanvas(canvasElement);
    this.surfaceCleanups = new WeakMap();
    this._bindGlobalEvents();
    this._buildSharedPresets();
  }

  _buildSharedPresets() {
    if (!this.registry.supported) return;
    // Shared optical filter presets tuned for each Liquid Glass UI archetype
    this.registry.upsertFilter("lg-filter-nav", {
      width: 680,
      height: 54,
      radius: 27,
      bevel: 18,
      scale: 28,
      blur: 1.5,
      chromatic: 0.16,
    });
    this.registry.upsertFilter("lg-filter-card-portrait", {
      width: 390,
      height: 460,
      radius: 34,
      bevel: 26,
      scale: 38,
      blur: 2.2,
      chromatic: 0.18,
    });
    this.registry.upsertFilter("lg-filter-card-landscape", {
      width: 440,
      height: 220,
      radius: 30,
      bevel: 24,
      scale: 34,
      blur: 2.0,
      chromatic: 0.16,
    });
    this.registry.upsertFilter("lg-filter-pill", {
      width: 170,
      height: 44,
      radius: 22,
      bevel: 15,
      scale: 26,
      blur: 1.2,
      chromatic: 0.2,
    });
    this.registry.upsertFilter("lg-filter-circle", {
      width: 42,
      height: 42,
      radius: 21,
      bevel: 15,
      scale: 22,
      blur: 1.0,
      chromatic: 0.22,
    });
    this.registry.upsertFilter("lg-filter-drawer", {
      width: 560,
      height: 480,
      radius: 28,
      bevel: 22,
      scale: 30,
      blur: 3.0,
      chromatic: 0.14,
    });
  }

  _bindGlobalEvents() {
    window.addEventListener(
      "pointermove",
      (evt) => {
        this.backdrop.setPointer(evt.clientX / window.innerWidth, evt.clientY / window.innerHeight);
        const hoveredEl = evt.target?.closest?.(".lg-interactive, .lg-card");
        if (hoveredEl) {
          const rect = hoveredEl.getBoundingClientRect();
          this.backdrop.setHoveredRect(rect);
          const lx = ((evt.clientX - rect.left) / Math.max(1, rect.width)) * 100;
          const ly = ((evt.clientY - rect.top) / Math.max(1, rect.height)) * 100;
          hoveredEl.style.setProperty("--mx", `${lx.toFixed(1)}%`);
          hoveredEl.style.setProperty("--my", `${ly.toFixed(1)}%`);
        } else {
          this.backdrop.setHoveredRect(null);
        }
      },
      { passive: true }
    );

    window.addEventListener(
      "pointerdown",
      (evt) => {
        const interactive = evt.target?.closest?.(".lg-interactive, .lg-card");
        this.backdrop.triggerRipple(evt.clientX, evt.clientY, interactive ? 1.15 : 0.75);
      },
      { passive: true }
    );
  }

  setDragReactive(active) {
    this.backdrop.setDragEnergy(active);
  }

  pulseAtElement(el) {
    if (!el) return;
    const rect = el.getBoundingClientRect();
    this.backdrop.triggerRipple(rect.left + rect.width * 0.5, rect.top + rect.height * 0.5, 1.35);
  }
}
