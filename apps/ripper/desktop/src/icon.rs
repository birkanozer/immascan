//! The disc in the tray, drawn: its colour is the state.

/// `size` x `size` pixels, RGBA: a disc with a hole and a white rim, which shows on a dark and on a light bar.
pub fn disc(rgb: [u8; 3], size: usize) -> Vec<u8> {
    const SUB: usize = 4; // samples per pixel and direction
    let mut pixels = Vec::with_capacity(size * size * 4);
    for y in 0..size {
        for x in 0..size {
            let (mut sum, mut hits) = ([0; 3], 0);
            for i in 0..SUB * SUB {
                let at = |pixel: usize, sub: usize| {
                    (pixel as f32 + (sub as f32 + 0.5) / SUB as f32) * 2.0 / size as f32 - 1.0
                };
                let colour = match at(x, i % SUB).hypot(at(y, i / SUB)) {
                    0.22..0.86 => rgb,
                    0.86..1.0 => [255; 3],
                    _ => continue,
                };
                hits += 1;
                for (sum, c) in sum.iter_mut().zip(colour) {
                    *sum += usize::from(c);
                }
            }
            pixels.extend(sum.map(|s| (s / hits.max(1)) as u8));
            pixels.push((hits * 255 / (SUB * SUB)) as u8);
        }
    }
    pixels
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_disc_with_a_hole() {
        for size in [16, 20, 32, 48] {
            let pixels = disc([1, 2, 3], size);
            assert_eq!(pixels.len(), size * size * 4);
            let at = |x: usize, y: usize| &pixels[(y * size + x) * 4..][..4];
            assert_eq!(at(size / 2, size / 2)[3], 0); // the hole
            assert_eq!(at(0, 0)[3], 0);
            assert_eq!(at(size / 4, size / 2), [1, 2, 3, 255]);
        }
    }
}
