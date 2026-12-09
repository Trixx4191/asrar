import { useId, useMemo } from "react";
import { brandSvg } from "../../brands";

// The logo files come from a bundled icon package (see brands.js), never from
// user input, so they are inlined: one-colour parts then follow CSS colour.
function useLogo(brand) {
  const suffix = useId().replace(/[^\w-]/g, "");
  return useMemo(() => brandSvg(brand.svg, suffix), [brand.svg, suffix]);
}

function a11y(label) {
  return label ? { role: "img", "aria-label": label } : { "aria-hidden": "true" };
}

// An app-icon tile: the company's own colours in light mode, and in dark mode a
// dark tile with the coloured logo, like iOS dark app icons.
export function BrandTile({ brand, className = "", label }) {
  const html = useLogo(brand);
  return (
    <span className={`tile brand-tile ${className}`.trim()} data-brand={brand.id} {...a11y(label)}
      style={{ "--brand-bg": brand.bg, "--brand-fg": brand.fg, "--brand-mark": brand.mark }}
      dangerouslySetInnerHTML={{ __html: html }} />
  );
}

// The bare logo at symbol size, for menus, chips and toolbar buttons.
export function BrandMark({ brand, className = "", label }) {
  const html = useLogo(brand);
  return (
    <span className={`brand-mark ${className}`.trim()} data-brand={brand.id} {...a11y(label)}
      style={{ "--brand-mark": brand.mark }} dangerouslySetInnerHTML={{ __html: html }} />
  );
}
