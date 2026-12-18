# Lessons learned

- A saved preview is not a reliable click target: Telegram moves controls and changes their appearance on hover. Full-directory rescans also became impractical with large download folders. See [automation-and-files.md](automation-and-files.md).
- A layout change once required legacy width translation; changing defaults also must not reset valid saved values. Do not remove compatibility code just because current defaults look correct.
- Multiplicative zoom and enlarged backing images were rejected. Private memory readings must not be presented as physical RAM usage.
- Permanent AppData build tools were rejected; do not restore them. Normal uv stderr progress was misclassified by AppVeyor PowerShell. A platform-dependent argument-order assertion passed on Linux and failed on Windows.
- In a related project, fewer deployed files increased total size because native libraries were duplicated and Qt layouts changed. Verify actual inventories, not file count. Unrequested build ceilings and package pins caused further regressions; measurements are diagnostic, not publication gates.
- A migration removed useful documentation and broke a funding URL. Compare retained comments and links with the baseline. A commit must describe real changes, not retained features.
