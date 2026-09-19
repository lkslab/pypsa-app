// Drop the local segment (+g<sha>.d<date>) and the .postN tag, then abbreviate .devN to .dN,
// so the badge keeps the release and dev count within the sidebar's width. The + split must
// come first: the local segment's date tag (.d<date>) would otherwise collide with the rewrite.
export const shortVersion = (version: string): string =>
  version
    .split("+")[0]
    .replace(/\.post\d+/, "")
    .replace(/\.dev(\d+)$/, ".d$1")
