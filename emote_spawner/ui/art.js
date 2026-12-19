// Shared artwork for the stream screens and the alerts: the mascot, the small icons, and the SVG gradients they use.
// Plain script (no modules): the Streamlabs browser source runs an older Chromium. Pages set C to the app's colours,
// then put artDefs() in an <svg><defs> before drawing.
let C = { ground: "#002ec1", night: "#170736", accent: "#f80af8", glow: "#01c9fd" };
const STAR_D = "M50 4C54 38 62 46 96 50C62 54 54 62 50 96C46 62 38 54 4 50C38 46 46 38 50 4z";
const HEART_D = "M50 88C20 66 6 50 6 32C6 18 17 8 30 8C39 8 46 13 50 21C54 13 61 8 70 8C83 8 94 18 94 32C94 50 80 66 50 88Z";
const BODY = "M70 18C96 18 112 40 112 66C112 92 94 104 70 104C46 104 28 92 28 66C28 40 44 18 70 18Z";

// Mix two #rrggbb colours: t = 0 gives a, 1 gives b (derived shades follow the four chosen colours)
function mix(a, b, t) {
  const p = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  const [x, y] = [p(a), p(b)];
  return "#" + x.map((v, i) => Math.round(v + (y[i] - v) * t).toString(16).padStart(2, "0")).join("");
}

// The gradients the mascot and icons use (by id), in the current colours
function artDefs() {
  const { ground: G, night: N, accent: P, glow: Y } = C;
  const stop = (o, c, a = 1) => `<stop offset="${o}" stop-color="${c}" stop-opacity="${a}"/>`;
  return `
    <radialGradient id="haloW">${stop(0, "#ffffff", .55)}${stop(1, "#ffffff", 0)}</radialGradient>
    <radialGradient id="haloP">${stop(0, P, .7)}${stop(1, P, 0)}</radialGradient>
    <radialGradient id="haloC">${stop(0, Y, .7)}${stop(1, Y, 0)}</radialGradient>
    <radialGradient id="orbP">${stop(0, P, .35)}${stop(1, P, 0)}</radialGradient>
    <radialGradient id="orbC">${stop(0, Y, .3)}${stop(1, Y, 0)}</radialGradient>
    <radialGradient id="moonG" cx=".35" cy=".35">${stop(0, "#ffffff")}${stop(.6, mix(P, "#ffffff", .82))}${stop(1, mix(P, "#ffffff", .45))}</radialGradient>
    <radialGradient id="bodyC" cx=".38" cy=".3" r=".8">${stop(0, mix(Y, "#ffffff", .5))}${stop(.45, mix(Y, G, .6))}${stop(1, N)}</radialGradient>
    <radialGradient id="bodyP" cx=".38" cy=".3" r=".8">${stop(0, mix(P, "#ffffff", .55))}${stop(.45, mix(P, N, .4))}${stop(1, N)}</radialGradient>
    <linearGradient id="mugG" x1="0" y1="0" x2="1" y2="0">${stop(0, mix(Y, "#ffffff", .5))}${stop(1, mix(Y, "#000000", .25))}</linearGradient>`;
}

/* ---------- mascot ---------- */
function mascot(face, acc, off) {
  const { accent: P, glow: Y } = C, col = off ? P : Y;
  const FACE = {
    awake: `<ellipse class="eye" cx="56" cy="62" rx="5" ry="7" fill="#fff"/><ellipse class="eye" cx="84" cy="62" rx="5" ry="7" fill="#fff"/><path d="M64 76q6 6 12 0" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"/>`,
    sleep: `<path d="M50 64q6 5 12 0M78 64q6 5 12 0" fill="none" stroke="#fff" stroke-width="3.5" stroke-linecap="round"/><circle cx="70" cy="78" r="3" fill="#fff"/><text class="z rise" x="100" y="22" fill="${Y}">z</text><text class="z rise b" x="108" y="14" fill="${Y}">z</text>`,
    happy: `<path d="M50 66q6-9 12 0M78 66q6-9 12 0" fill="none" stroke="#fff" stroke-width="3.5" stroke-linecap="round"/><path d="M62 76q8 10 16 0z" fill="#fff"/>`,
  };
  const ACC = {
    phones: `<path d="M30 60C30 6 110 6 110 60" fill="none" stroke="#fff" stroke-width="5"/>
      <rect x="20" y="50" width="16" height="26" rx="7" fill="${P}" stroke="#fff" stroke-width="2"/><rect x="104" y="50" width="16" height="26" rx="7" fill="${P}" stroke="#fff" stroke-width="2"/>
      <rect x="23" y="54" width="4" height="12" rx="2" fill="#fff" opacity=".6"/><rect x="107" y="54" width="4" height="12" rx="2" fill="#fff" opacity=".6"/>`,
    mug: `<path d="M120 92q8 0 8 8t-8 8" fill="none" stroke="${Y}" stroke-width="4"/>
      <rect x="100" y="88" width="22" height="24" rx="5" fill="url(#mugG)" stroke="#fff" stroke-width="2"/><rect x="104" y="92" width="4" height="14" rx="2" fill="#fff" opacity=".6"/>
      <path class="rise" d="M106 82q-4-6 0-12t0-12" fill="none" stroke="#fff" stroke-width="2.5" stroke-linecap="round" opacity=".8"/>
      <path class="rise b" d="M114 82q-4-6 0-12t0-12" fill="none" stroke="#fff" stroke-width="2.5" stroke-linecap="round" opacity=".8"/>`,
    wave: "",
    cap: `<path d="M34 40Q70 -2 106 34Q120 40 126 58Q112 44 98 42Z" fill="${P}"/><path d="M50 22Q70 6 92 16" fill="none" stroke="#fff" stroke-width="3" opacity=".45" stroke-linecap="round"/>
      <path d="M32 40Q70 20 108 36" fill="none" stroke="#fff" stroke-width="8" stroke-linecap="round"/><circle cx="126" cy="60" r="8" fill="#fff"/><circle cx="123" cy="57" r="3" fill="${Y}" opacity=".5"/>`,
  };
  return `<ellipse cx="70" cy="122" rx="36" ry="5" fill="#000" opacity=".3"/>
    <ellipse cx="54" cy="112" rx="11" ry="7" fill="${col}" stroke="#fff" stroke-width="1.5"/><ellipse cx="86" cy="112" rx="11" ry="7" fill="${col}" stroke="#fff" stroke-width="1.5"/>
    <path d="M30 76q-14 6-12 20" fill="none" stroke="${col}" stroke-width="8" stroke-linecap="round"/>
    <path class="${acc === "wave" ? "wave" : ""}" d="M110 76q14 6 12 20" fill="none" stroke="${col}" stroke-width="8" stroke-linecap="round"/>
    <path d="${BODY}" fill="none" stroke="${col}" stroke-width="14" opacity=".22"/>
    <path d="${BODY}" fill="url(#${off ? "bodyP" : "bodyC"})" stroke="${col}" stroke-width="4"/>
    <path d="M40 86Q70 108 100 86" fill="none" stroke="#000" stroke-width="6" opacity=".18" stroke-linecap="round"/>
    <ellipse cx="52" cy="38" rx="13" ry="7" fill="#fff" opacity=".55" transform="rotate(-28 52 38)"/><circle cx="68" cy="30" r="3" fill="#fff" opacity=".75"/>
    <circle cx="46" cy="74" r="6" fill="${P}" opacity=".75"/><circle cx="94" cy="74" r="6" fill="${P}" opacity=".75"/>
    ${FACE[face]}${ACC[acc]}`;
}

function icon(item) {
  const { accent: P, glow: Y } = C;
  return {
    cheer: `<circle cx="50" cy="50" r="62" fill="url(#haloP)"/><path d="M50 6L88 40L50 94L12 40Z" fill="${P}" stroke="#fff" stroke-width="4" stroke-linejoin="round"/><path d="M12 40H88M50 6L34 40L50 94L66 40Z" fill="none" stroke="#fff" stroke-width="3" opacity=".55"/>`,
    sub: `<circle cx="50" cy="50" r="62" fill="url(#haloC)"/><path d="M50 6l13 27 30 4-22 21 5 30-26-14-26 14 5-30L7 37l30-4z" fill="${Y}" stroke="#fff" stroke-width="4" stroke-linejoin="round"/><ellipse cx="40" cy="36" rx="6" ry="4" fill="#fff" opacity=".6"/>`,
    follow: `<circle cx="50" cy="50" r="62" fill="url(#haloP)"/><path d="${HEART_D}" fill="${P}" stroke="#fff" stroke-width="4"/><ellipse cx="28" cy="28" rx="8" ry="5" fill="#fff" opacity=".6" transform="rotate(-30 28 28)"/>`,
    donation: `<circle cx="50" cy="50" r="62" fill="url(#haloC)"/><circle cx="50" cy="50" r="42" fill="${Y}" stroke="#fff" stroke-width="4"/><circle cx="50" cy="50" r="31" fill="none" stroke="#fff" stroke-width="3" opacity=".55"/><path d="M58 36a14 14 0 1 0 0 28M36 46h18M36 54h18" fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round"/>`,
    power_up: `<circle cx="50" cy="50" r="62" fill="url(#haloC)"/><path d="M58 4L18 56H46L38 96L82 40H54Z" fill="${Y}" stroke="#fff" stroke-width="4" stroke-linejoin="round"/><path d="M52 16L34 46" stroke="#fff" stroke-width="4" stroke-linecap="round" opacity=".6"/>`,
    raid: `<circle cx="50" cy="50" r="62" fill="url(#haloP)"/><path d="M50 4C70 18 76 44 68 70H32C24 44 30 18 50 4Z" fill="${P}" stroke="#fff" stroke-width="4" stroke-linejoin="round"/><circle cx="50" cy="38" r="9" fill="#fff" opacity=".85"/><path d="M32 62L16 80L34 76M68 62L84 80L66 76" fill="${Y}" stroke="#fff" stroke-width="3" stroke-linejoin="round"/><path d="M42 76Q50 98 58 76" fill="${Y}" stroke="#fff" stroke-width="3"/>`,
    streak: `<circle cx="50" cy="50" r="62" fill="url(#haloP)"/><path d="M50 4C56 24 78 34 78 62A28 28 0 0 1 22 62C22 46 32 38 36 26C40 38 46 40 48 40C46 28 46 16 50 4Z" fill="${P}" stroke="#fff" stroke-width="4" stroke-linejoin="round"/><path d="M50 50C54 60 64 64 64 74A14 14 0 0 1 36 74C36 66 42 62 44 56C46 62 48 62 50 50Z" fill="${Y}"/>`,
  }[item === "bits" ? "cheer" : item];
}

