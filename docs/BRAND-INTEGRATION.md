# EyeNine brand integration

The desktop UI implements EyeNine Brand System v1.0 directly from the approved handoff.

- `src/eyenine/styles.py` maps the supplied light and dark color tokens without runtime recoloring.
- `src/eyenine/brand.py` loads the bundled OFL fonts and purpose-built artwork.
- Manrope is used for display headings, Inter for interface content, and JetBrains Mono for technical values.
- The horizontal full-color logo is used on light surfaces; the supplied reversed export is used on dark surfaces.
- Platform application icons are included under `packaging/icons/` and the Linux hicolor tree.
- Dedicated light-on-dark and dark-on-light tray exports are selected with the active application theme.
- Status is always paired with a text label or icon, and light-theme green text uses accessible lime (`#3A7C0A`).

Do not recreate the wordmark in type, recolor it, crop its transparent padding, or substitute the tray artwork with a scaled application icon. Runtime assets include their original safe area and proportions.
