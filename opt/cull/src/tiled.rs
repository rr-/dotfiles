//! Images larger than the renderer's texture limit, split into a grid of
//! textures that draw as one.

use sdl3::{
    pixels::PixelFormat,
    render::{Canvas, FPoint, FRect, ScaleMode, Texture, TextureCreator},
    video::{Window, WindowContext},
};

/// The largest texture side the renderer accepts.
pub fn max_size(canvas: &Canvas<Window>) -> u32 {
    let size = unsafe {
        let properties = sdl3::sys::render::SDL_GetRendererProperties(canvas.raw());
        sdl3::sys::properties::SDL_GetNumberProperty(
            properties,
            sdl3::sys::render::SDL_PROP_RENDERER_MAX_TEXTURE_SIZE_NUMBER,
            0,
        )
    };
    // 0 means the renderer has no limit to report; 4096 is safe everywhere
    if size > 0 {
        size.min(u32::MAX as i64) as u32
    } else {
        4096
    }
}

struct Tile<'a> {
    texture: Texture<'a>,
    x: u32,
    y: u32,
    width: u32,
    height: u32,
}

pub struct Tiled<'a> {
    tiles: Vec<Tile<'a>>,
}

/// The (start, length) spans that cover `total` in pieces of at most `limit`.
fn spans(total: u32, limit: u32) -> impl Iterator<Item = (u32, u32)> {
    (0..total)
        .step_by(limit as usize)
        .map(move |start| (start, limit.min(total - start)))
}

impl<'a> Tiled<'a> {
    pub fn new(
        creator: &'a TextureCreator<WindowContext>,
        width: u32,
        height: u32,
        pixels: &[u8],
        limit: u32,
    ) -> Result<Self, String> {
        let mut tiles = Vec::new();
        for (y, tile_height) in spans(height, limit) {
            for (x, tile_width) in spans(width, limit) {
                let texture = creator
                    .create_texture_static(PixelFormat::RGBA32, tile_width, tile_height)
                    .map_err(|error| error.to_string())?;
                tiles.push(Tile {
                    texture,
                    x,
                    y,
                    width: tile_width,
                    height: tile_height,
                });
            }
        }
        let mut tiled = Tiled { tiles };
        tiled.update(pixels, width)?;
        Ok(tiled)
    }

    /// Replace the pixels of the whole image, `width` pixels per row.
    pub fn update(&mut self, pixels: &[u8], width: u32) -> Result<(), String> {
        let pitch = width as usize * 4;
        for tile in &mut self.tiles {
            let offset = tile.y as usize * pitch + tile.x as usize * 4;
            tile.texture
                .update(None, &pixels[offset..], pitch)
                .map_err(|error| error.to_string())?;
        }
        Ok(())
    }

    pub fn set_scale_mode(&mut self, mode: ScaleMode) {
        for tile in &mut self.tiles {
            tile.texture.set_scale_mode(mode);
        }
    }

    /// Draw the image of `width` × `height` into `rect`, turned by
    /// `rotation` degrees around the middle of `rect`.
    pub fn draw(
        &self,
        canvas: &mut Canvas<Window>,
        rect: FRect,
        width: u32,
        height: u32,
        rotation: f64,
    ) -> Result<(), String> {
        let scale_x = rect.w / width as f32;
        let scale_y = rect.h / height as f32;
        for tile in &self.tiles {
            let left = tile.x as f32 * scale_x;
            let top = tile.y as f32 * scale_y;
            let destination = FRect::new(
                rect.x + left,
                rect.y + top,
                tile.width as f32 * scale_x,
                tile.height as f32 * scale_y,
            );
            // every tile turns around the middle of the whole image
            let center = FPoint::new(rect.w / 2.0 - left, rect.h / 2.0 - top);
            canvas
                .copy_ex(
                    &tile.texture,
                    None,
                    destination,
                    rotation,
                    center,
                    false,
                    false,
                )
                .map_err(|error| error.to_string())?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn spans_cover_the_side_without_overlap() {
        assert_eq!(
            spans(17915, 16384).collect::<Vec<_>>(),
            [(0, 16384), (16384, 1531)]
        );
        assert_eq!(spans(1366, 16384).collect::<Vec<_>>(), [(0, 1366)]);
        assert_eq!(
            spans(8192, 4096).collect::<Vec<_>>(),
            [(0, 4096), (4096, 4096)]
        );
    }
}
