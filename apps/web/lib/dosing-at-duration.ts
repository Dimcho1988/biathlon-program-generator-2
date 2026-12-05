import type {DosingModel} from "./models";

// Match the rendered line segments on the chart's logarithmic time axis.
export function dosingAtDuration(points: DosingModel["points"], seconds: number) {
  const right = points.findIndex(point => point.duration_s >= seconds);
  if (right < 0) return null;
  const end = points[right];
  if (end.duration_s === seconds) return end;
  if (right === 0) return null;
  const start = points[right - 1];
  const fraction = Math.log(seconds / start.duration_s) / Math.log(end.duration_s / start.duration_s);
  const mix = (a: number, b: number) => a + fraction * (b - a);
  return {
    speed_kmh: mix(start.speed_kmh, end.speed_kmh),
    test_speed_kmh: mix(start.test_speed_kmh, end.test_speed_kmh),
    index_speed_kmh: mix(start.index_speed_kmh, end.index_speed_kmh),
  };
}
