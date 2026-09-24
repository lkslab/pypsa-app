/** Path helpers for naming a network after the file it was read from. */

export const basename = (path: string) => path.split(/[\\/]/).pop() ?? path

/** "…/base_s_50_2030.nc" → "base_s_50_2030": the basename with exactly one network suffix stripped. */
export const fileStem = (path: string) => basename(path).replace(/\.(nc|h5|xlsx)$/i, "")
