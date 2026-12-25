/** Package PDF.js runtime resources alongside the application for local browser rendering. */

import { cpSync } from 'node:fs'
import { join } from 'node:path'
import { defineConfig } from 'vite'

// PDF.js requests these files by name on demand, including fonts and scan decoders.
export default defineConfig({
  plugins: [{
    name: 'pdfjs-assets',
    apply: 'build',
    writeBundle({ dir }) {
      for (const folder of ['cmaps', 'standard_fonts', 'iccs', 'wasm']) {
        cpSync(join('node_modules/pdfjs-dist', folder), join(dir!, 'pdfjs', folder), { recursive: true })
      }
    },
  }],
})
