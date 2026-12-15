import {useEffect, useState, type ReactNode} from 'react';
import Mermaid from '@theme-original/Mermaid';
import type MermaidType from '@theme/Mermaid';
import type {WrapperProps} from '@docusaurus/types';

// Mermaid's flowchart tooltips call `selection.transition()`, which exists
// only once `d3-transition` has been evaluated. `d3` is marked
// side-effect-free, so webpack drops that module from the bundle and every
// hover over a diagram node threw "transition is not a function".
//
// Load it here, on demand, so only pages that render a diagram pay for it,
// and render the diagram once it is in place.
let transitionReady: Promise<unknown> | null = null;

function loadTransition(): Promise<unknown> {
  transitionReady ??= import('d3-transition');
  return transitionReady;
}

type Props = WrapperProps<typeof MermaidType>;

export default function MermaidWrapper(props: Props): ReactNode {
  const [ready, setReady] = useState(false);

  useEffect(() => {
    let mounted = true;
    // A failed load still renders the diagram, only without tooltip fades.
    void loadTransition()
      .catch(() => undefined)
      .then(() => {
        if (mounted) {
          setReady(true);
        }
      });
    return () => {
      mounted = false;
    };
  }, []);

  return ready ? <Mermaid {...props} /> : null;
}
