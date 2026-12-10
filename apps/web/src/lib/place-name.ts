const COORDINATES = /^-?\d+(\.\d+)?, ?-?\d+(\.\d+)?$/; // keep in step with COORDINATES in metadata.py

/** Name for a place set on the map: a named place keeps its name when the pin moves, a place
 *  that is only coordinates is renamed to the new ones. */
export function mapPlaceName(previous: string | undefined, lat: number, lon: number): string {
  return previous && !COORDINATES.test(previous) ? previous : `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
}
