# Poster (36 x 24 in, landscape)

`poster.html` is the source; `poster.pdf` is the export.

The layout follows the system, not the current numbers. The centre figure shows the drama manager on one real
decision (self-play session fix2-0000, turn 8: the player's input, the eligible and ineligible beats, scorer B's
logged scores, probabilities and reasons, and the beat that was sampled), with the three places a trained model
takes over marked in colour. Below it, one column per model, M1, M2, M3. M1 is wider and carries a diagram of how one logged decision becomes
training data (freeze the history, pair the candidates, ask the judge in both orders, train a Bradley-Terry
reward), following `backend/ml/m1/README.md` on branch `jingruiym1`. M2 and M3 have the same three cells (data and labels, model, results).


Design: palette and type come from the game's own world. Shipping-label red and DIN lettering for the crate
(title only), a linen sheet with near-black ink, kraft board for the beats on the shelf, and wine, rain
blue and lamp amber for M1, M2 and M3 (checked for colour-blind separation). Charter is the reading face.
Both typefaces ship with macOS; export on a Mac, or the fallbacks will change the layout. Every number sits in the JSON block `#poster-data` at the bottom of `poster.html`; after a
new training run, edit it there and export again.

Export (from this directory):

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new --no-pdf-header-footer \
  --virtual-time-budget=4000 --print-to-pdf=poster.pdf "file://$PWD/poster.html"
```

Sources of the numbers: M2 and M3 from `backend/ml/task2/final/FINAL.md` and `figures_data.json` (branch
`m3-guard`); M1 from `backend/ml/registry/m1/comparison_2026-11-28.md` (branch `jingruiym1`); self-play counts
from the packed rounds on `main`. The screenshot is `../midterm/figures/play.jpg`.
