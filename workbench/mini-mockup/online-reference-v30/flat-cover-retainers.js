import { frontFrame, frontPaperQuad } from '../front-shell.js';

// Place the measured closed front in the open photo. Only the lid to the
// right of the hinge is visible; the 8 mm spine belongs to the other half.
export function flatCoverPlacement(openQuad) {
  const [x, y, w, h] = frontFrame.destination;
  const [[hinge, top], , [right, bottom]] = openQuad([967, 165, 698, 675]);
  const scale = (bottom - top) / h;
  const dx = right - (x + w) * scale;
  const dy = bottom - (y + h) * scale;
  const project = quad => quad.map(([u, v]) => [dx + u * scale, dy + v * scale]);
  const unproject = quad => quad.map(([u, v]) => [(u - dx) / scale, (v - dy) / scale]);
  return { hinge, bottom, scale, dx, dy, project, unproject, paper: project(frontPaperQuad) };
}

// Carry the hinge's soft contact shadow onto the lid without blurring the rail.
export function blendHingeShadow(ctx, { hinge, bottom }, size) {
  const x = Math.round(hinge * size), y = Math.ceil(bottom * size);
  const strip = document.createElement('canvas');
  strip.width = Math.ceil(.022 * size);
  strip.height = Math.ceil(.04 * size);
  const s = strip.getContext('2d');
  s.drawImage(ctx.canvas, x - 2, y, 2, strip.height, 0, 0, strip.width, strip.height);
  const fade = s.createLinearGradient(0, 0, strip.width, 0);
  fade.addColorStop(0, '#fff');
  fade.addColorStop(1, '#fff0');
  s.globalCompositeOperation = 'destination-in';
  s.fillStyle = fade;
  s.fillRect(0, 0, strip.width, strip.height);
  ctx.drawImage(strip, x, y);
}
