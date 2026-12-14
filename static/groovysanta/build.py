"""Rebuild the production JavaScript after editing the renderer or timeline."""
from pathlib import Path
import json
root=Path(__file__).parent
states=json.loads((root/'timeline.json').read_text())['states']
assets=sorted(p.stem for p in (root/'assets').glob('*.png'))
source=(root/'source'/'renderer.template.js').read_text()
(root/'GroovySanta-ipad.js').write_text(source.replace('__TIMELINE__',json.dumps(states,ensure_ascii=False)).replace('__ASSET_NAMES__',json.dumps(assets)))
