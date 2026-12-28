/** The background a logo needs to be seen on the app's light and dark pages: a logo is drawn for
    one or the other and does not say which. 'light' when it would vanish on a dark page, 'dark'
    when it would on a light one, null when it needs none, as with an image that fills its own
    rectangle. */
export type LogoBackground = 'light' | 'dark' | null

const SIDE = 64 // pixels: enough to tell its colours

const WHITE = 1 // relative luminance, as the contrast ratios of WCAG count it
const NEAR_BLACK = 0.0065 // --surface in the dark theme

/** A logo shows on a page when this share of what it draws has this much contrast with it. Thin dark blues
    and greens are lost on black well before yellows and oranges are on white, so black asks for
    more contrast. Set by looking at the logos of 57 real boards on both. */
const ON_WHITE = { contrast: 1.6, share: 0.5 }
const ON_BLACK = { contrast: 3, share: 0.65 }

export function backgroundFor(image: HTMLImageElement): LogoBackground {
  const scale = Math.min(1, SIDE / Math.max(image.naturalWidth, image.naturalHeight))
  const canvas = document.createElement('canvas')
  canvas.width = Math.max(1, Math.round(image.naturalWidth * scale))
  canvas.height = Math.max(1, Math.round(image.naturalHeight * scale))
  const context = canvas.getContext('2d')
  if (context === null) return null
  context.drawImage(image, 0, 0, canvas.width, canvas.height)
  const { data } = context.getImageData(0, 0, canvas.width, canvas.height)

  let drawn = 0
  let seenOnWhite = 0
  let seenOnBlack = 0
  for (let at = 0; at < data.length; at += 4) {
    if (data[at + 3] < 128) continue // more transparent than not
    drawn += 1
    const own = luminance(data[at], data[at + 1], data[at + 2])
    if (contrast(own, WHITE) >= ON_WHITE.contrast) seenOnWhite += 1
    if (contrast(own, NEAR_BLACK) >= ON_BLACK.contrast) seenOnBlack += 1
  }
  if (drawn === 0 || drawn >= canvas.width * canvas.height * 0.95) return null

  const showsOnWhite = seenOnWhite / drawn >= ON_WHITE.share
  const showsOnBlack = seenOnBlack / drawn >= ON_BLACK.share
  if (showsOnWhite === showsOnBlack) return null
  return showsOnWhite ? 'light' : 'dark'
}

function luminance(red: number, green: number, blue: number): number {
  return 0.2126 * linear(red) + 0.7152 * linear(green) + 0.0722 * linear(blue)
}

function linear(channel: number): number {
  const value = channel / 255
  return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4
}

function contrast(one: number, other: number): number {
  return (Math.max(one, other) + 0.05) / (Math.min(one, other) + 0.05)
}
