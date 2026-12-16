import { page } from '../lib/registry.mjs';

export function build() {
  page({ path: '/studio/', nav: 'studio', file: 'studio/index.html', title: 'Freeweights Studio', desc: 'Check engine availability and hardware support before training a model on your computer.', body: `
<div class="wrap page-head">
  <div class="eyebrow mono"><b>alt</b>.freeweights.studio</div>
  <h1 class="ph1">Freeweights Studio</h1>
  <p class="lead">Fine-tune a model on your own computer with Allternit Tune. Start with a signed model from the catalog and check which training methods your computer supports.</p>
  <p><a class="btn" href="/alt.freeweights/">Browse the catalog</a></p>
</div>
<div class="wrap sec">
  <h2 class="h2">Check your computer</h2>
  <p>Sign in to Allternit on the computer you plan to use. In Gizzi Code, run <code>gizzi studio engines</code> to see installed engines, training methods and hardware compatibility.</p>
  <p>If training is unavailable, check the reason shown for the engine. A CPU fallback can take much longer than a supported GPU.</p>
  <h2 class="h2">Before you train</h2>
  <p>Check the model license and available memory. Open Freeweights Studio in Allternit to choose a model and review the job settings. Training runs on the selected computer.</p>
</div>` });
}
