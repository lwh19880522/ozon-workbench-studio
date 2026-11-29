(() => {
  "use strict";
  if (document.getElementById("frost-space-canvas")) return;

  const canvas = document.createElement("canvas");
  canvas.id = "frost-space-canvas";
  canvas.setAttribute("aria-hidden", "true");
  document.body.prepend(canvas);
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const noiseCanvas = document.createElement("canvas");
  noiseCanvas.width = 96;
  noiseCanvas.height = 96;
  const nctx = noiseCanvas.getContext("2d");
  if (nctx) {
    const img = nctx.createImageData(96, 96);
    let seed = 1337;
    for (let i = 0; i < img.data.length; i += 4) {
      seed = (seed * 16807) % 2147483647;
      const v = seed & 255;
      img.data[i] = v;
      img.data[i + 1] = v;
      img.data[i + 2] = v;
      img.data[i + 3] = 255;
    }
    nctx.putImageData(img, 0, 0);
  }
  const grainPattern = ctx.createPattern(noiseCanvas, "repeat");

  const isDark = () => {
    const d = document.documentElement.dataset;
    return d.theme === "dark" || d.appearance === "dark";
  };

  const drawLeafSprig = (c, ox, oy, scale, flip, color) => {
    c.save();
    c.translate(ox, oy);
    c.scale(flip ? -scale : scale, scale);
    c.fillStyle = color;
    c.strokeStyle = color;
    c.lineWidth = 2.6;
    c.beginPath();
    c.moveTo(0, 0);
    c.quadraticCurveTo(64, 58, 128, 168);
    c.stroke();
    const leaves = [
      [34, 34, -0.55, 42, 13], [48, 52, 0.72, 38, 12],
      [68, 76, -0.45, 48, 14], [82, 102, 0.85, 44, 13],
      [102, 128, -0.35, 42, 12], [116, 152, 0.65, 36, 11]
    ];
    for (const [x, y, ang, rx, ry] of leaves) {
      c.save();
      c.translate(x, y);
      c.rotate(ang);
      c.beginPath();
      c.ellipse(rx * 0.7, 0, rx, ry, 0, 0, Math.PI * 2);
      c.fill();
      c.restore();
    }
    c.restore();
  };

  const renderSpace = () => {
    const w = Math.max(320, window.innerWidth);
    const h = Math.max(320, window.innerHeight);
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const dark = isDark();

    // 1. Warm travertine plaster / evening studio base wall
    const wall = ctx.createLinearGradient(0, 0, w, h);
    if (dark) {
      wall.addColorStop(0, "#1d1915");
      wall.addColorStop(0.5, "#131518");
      wall.addColorStop(1, "#0b0c0e");
    } else {
      wall.addColorStop(0, "#e5dbcc");
      wall.addColorStop(0.48, "#cfc0ac");
      wall.addColorStop(1, "#b19d86");
    }
    ctx.fillStyle = wall;
    ctx.fillRect(0, 0, w, h);

    // 2. Sculptural arched wall niche
    const archX = w * 0.84;
    const archR = Math.min(w * 0.21, 290);
    const archTop = h * 0.23;
    const archBot = h * 0.62;
    ctx.save();
    ctx.beginPath();
    ctx.arc(archX, archTop, archR, Math.PI, 0, false);
    ctx.lineTo(archX + archR, archBot);
    ctx.lineTo(archX - archR, archBot);
    ctx.closePath();
    const niche = ctx.createLinearGradient(archX - archR, archTop - archR, archX + archR, archBot);
    if (dark) {
      niche.addColorStop(0, "#18332a");
      niche.addColorStop(0.65, "#10221c");
      niche.addColorStop(1, "#0b1512");
    } else {
      niche.addColorStop(0, "#9a8670");
      niche.addColorStop(0.6, "#7b6855");
      niche.addColorStop(1, "#615040");
    }
    ctx.fillStyle = niche;
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.strokeStyle = dark ? "rgba(232, 174, 108, 0.28)" : "rgba(255, 248, 236, 0.56)";
    ctx.stroke();
    ctx.restore();

    // 3. Fluted limestone / dark basalt architectural column on left edge
    const colW = Math.max(88, Math.min(w * 0.165, 230));
    const shadowG = ctx.createLinearGradient(colW, 0, colW + 76, 0);
    shadowG.addColorStop(0, dark ? "rgba(0,0,0,0.68)" : "rgba(56,40,26,0.42)");
    shadowG.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = shadowG;
    ctx.fillRect(colW, 0, 76, h);

    const flutes = 5;
    const fw = colW / flutes;
    for (let i = 0; i < flutes; i++) {
      const fx = i * fw;
      const fg = ctx.createLinearGradient(fx, 0, fx + fw, 0);
      if (dark) {
        fg.addColorStop(0, "#2a241e");
        fg.addColorStop(0.28, "#171513");
        fg.addColorStop(0.75, "#121211");
        fg.addColorStop(1, "#362b21");
      } else {
        fg.addColorStop(0, "#efe6d8");
        fg.addColorStop(0.32, "#c8b8a4");
        fg.addColorStop(0.76, "#a5927d");
        fg.addColorStop(1, "#f4ece0");
      }
      ctx.fillStyle = fg;
      ctx.fillRect(fx, 0, fw + 0.6, h);
    }

    // 4. Diagonal architectural window light beams & louver shadow mullions
    ctx.save();
    ctx.fillStyle = dark ? "rgba(6, 7, 9, 0.34)" : "rgba(58, 42, 28, 0.18)";
    ctx.fillRect(0, 0, w, h);

    const beams = [
      [w * 0.04, 0, w * 0.19, 0.62],
      [w * 0.28, 0, w * 0.16, 0.58],
      [w * 0.50, 0, w * 0.15, 0.54],
      [w * 0.72, 0, w * 0.14, 0.52]
    ];
    const slant = h * 0.56;
    for (const [bx, by, bw, alpha] of beams) {
      ctx.beginPath();
      ctx.moveTo(bx, by - 20);
      ctx.lineTo(bx + bw, by - 20);
      ctx.lineTo(bx + bw + slant, h + 20);
      ctx.lineTo(bx + slant, h + 20);
      ctx.closePath();
      const bg = ctx.createLinearGradient(bx, 0, bx + slant, h);
      if (dark) {
        bg.addColorStop(0, `rgba(244, 184, 110, ${(alpha * 0.52).toFixed(2)})`);
        bg.addColorStop(0.55, `rgba(218, 148, 78, ${(alpha * 0.32).toFixed(2)})`);
        bg.addColorStop(1, "rgba(180, 116, 56, 0.06)");
      } else {
        bg.addColorStop(0, `rgba(255, 250, 238, ${(alpha * 1.15).toFixed(2)})`);
        bg.addColorStop(0.6, `rgba(252, 240, 218, ${(alpha * 0.82).toFixed(2)})`);
        bg.addColorStop(1, "rgba(246, 228, 200, 0.24)");
      }
      ctx.fillStyle = bg;
      ctx.fill();
    }

    ctx.fillStyle = dark ? "rgba(5, 6, 8, 0.56)" : "rgba(64, 46, 32, 0.26)";
    ctx.beginPath();
    ctx.moveTo(0, h * 0.27);
    ctx.lineTo(w, h * 0.22);
    ctx.lineTo(w, h * 0.255);
    ctx.lineTo(0, h * 0.305);
    ctx.closePath();
    ctx.fill();
    ctx.restore();

    // 5. Botanical olive branch shadow silhouette
    const leafCol = dark ? "rgba(12, 30, 24, 0.52)" : "rgba(34, 52, 40, 0.28)";
    drawLeafSprig(ctx, w * 0.96, -12, Math.min(w / 1200, 1.15), true, leafCol);
    drawLeafSprig(ctx, -10, h * 0.52, Math.min(w / 1500, 0.85), false, leafCol);

    // 6. Deep walnut architectural console slab across lower horizon
    const deskY1 = h * 0.74;
    const deskY2 = h * 0.70;
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(0, deskY1);
    ctx.lineTo(w, deskY2);
    ctx.lineTo(w, h);
    ctx.lineTo(0, h);
    ctx.closePath();
    const walnut = ctx.createLinearGradient(0, deskY2, 0, h);
    if (dark) {
      walnut.addColorStop(0, "#231710");
      walnut.addColorStop(0.24, "#160e0a");
      walnut.addColorStop(1, "#090605");
    } else {
      walnut.addColorStop(0, "#4c3221");
      walnut.addColorStop(0.22, "#372316");
      walnut.addColorStop(1, "#21140c");
    }
    ctx.fillStyle = walnut;
    ctx.fill();
    ctx.clip();

    ctx.strokeStyle = dark ? "rgba(218, 158, 96, 0.08)" : "rgba(255, 226, 190, 0.09)";
    ctx.lineWidth = 1.2;
    for (let i = 0; i < 22; i++) {
      const gy = deskY2 + (i / 22) * (h - deskY2);
      ctx.beginPath();
      ctx.moveTo(0, gy + 6);
      ctx.bezierCurveTo(w * 0.35, gy - 4, w * 0.65, gy + 8, w, gy - 2);
      ctx.stroke();
    }

    const pool = ctx.createRadialGradient(w * 0.64, deskY2 + 30, 12, w * 0.64, deskY2 + 60, w * 0.36);
    pool.addColorStop(0, dark ? "rgba(232, 168, 98, 0.18)" : "rgba(255, 232, 194, 0.24)");
    pool.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = pool;
    ctx.fillRect(0, deskY2, w, h - deskY2);
    ctx.restore();

    ctx.strokeStyle = dark ? "rgba(222, 162, 98, 0.34)" : "rgba(255, 236, 206, 0.58)";
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(0, deskY1);
    ctx.lineTo(w, deskY2);
    ctx.stroke();

    // 7. Subtle tactile matte stone plaster grain
    if (grainPattern) {
      ctx.save();
      ctx.globalAlpha = dark ? 0.032 : 0.04;
      ctx.fillStyle = grainPattern;
      ctx.fillRect(0, 0, w, h);
      ctx.restore();
    }
  };

  let resizeTimer = 0;
  const onResize = () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(renderSpace, 100);
  };
  window.addEventListener("resize", onResize, { passive: true });

  const mo = new MutationObserver(renderSpace);
  mo.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-theme", "data-appearance", "class"]
  });

  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  let rafId = 0;
  let lastX = 24;
  let lastY = 12;
  const onPointerMove = (e) => {
    lastX = Math.round((e.clientX / Math.max(1, window.innerWidth)) * 100);
    lastY = Math.round((e.clientY / Math.max(1, window.innerHeight)) * 100);
    if (rafId) return;
    rafId = requestAnimationFrame(() => {
      rafId = 0;
      const shellEl = document.querySelector(".wb-shell");
      if (shellEl) {
        shellEl.style.setProperty("--mx", lastX + "%");
        shellEl.style.setProperty("--my", lastY + "%");
      }
    });
  };
  if (!reduced) window.addEventListener("pointermove", onPointerMove, { passive: true });

  window.addEventListener("pagehide", () => {
    clearTimeout(resizeTimer);
    if (rafId) cancelAnimationFrame(rafId);
    window.removeEventListener("resize", onResize);
    if (!reduced) window.removeEventListener("pointermove", onPointerMove);
    mo.disconnect();
    canvas.width = 0;
    canvas.height = 0;
  }, { once: true });

  renderSpace();
})();
