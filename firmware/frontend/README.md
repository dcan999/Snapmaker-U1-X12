# Editable touchscreen reference

Source revision `da8e899ea4a358112502ba4026c90e131c4f7de8`, directory `react/`. The application manifest identifies v1.3.25. The editable project covers the base UI. The managed kiosk serves additional and replacement scripts from the parent software tree.

## Clean build

Tested on Linux with Node 24.24.0 and pnpm 11.25.0. Start in a fresh checkout with no dist directory. Earlier generated output can change Tailwind scanning.

```sh
pnpm install --frozen-lockfile --ignore-scripts
pnpm exec tsc --noEmit
pnpm build
```

| Asset | Clean build | Printer base |
| --- | --- | --- |
| JavaScript | index-eo1KgZ-g.js | index-BdBzjHQK.js |
| CSS | index-BjVwuPNg.css | index-BxD_aZyp.css |

Both assets differ by SHA-256. The captured JavaScript includes a separately formatted toolchange section. Functional equivalence remains unverified. Keep the captured files and route table intact until build provenance, API behavior, and the 480 × 320 layout have been checked. The offline reconstruction tool never reads this directory.

The six WOFFs come from the same source revision. Inter and Space Mono license texts are included in public/fonts, sourced from google/fonts under ofl/inter and ofl/spacemono with the Inter font's embedded copyright retained.
