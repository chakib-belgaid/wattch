import type {ReactNode} from 'react';
import styles from './home.module.css';

// Renders recorded terminal output with its ANSI colours, so a demo looks
// like the tool it shows. Handles the SGR codes these recordings use: reset,
// bold, dim, the 16 basic colours and xterm 256-colour indices we map below.

interface Span {
  text: string;
  fg?: string;
  bg?: string;
  dim?: boolean;
  bold?: boolean;
}

const BASIC = ['black', 'red', 'green', 'yellow', 'blue', 'magenta', 'cyan', 'white'];
// xterm 256-colour indices pyinstrument uses for the user's own frames.
const XTERM: Record<number, string> = {15: 'var(--term-white)', 24: 'var(--term-frame)'};
const SGR = new RegExp('\\u001b\\[([0-9;]*)m', 'g');

function parseAnsi(input: string): Span[] {
  const spans: Span[] = [];
  let style: Omit<Span, 'text'> = {};
  let last = 0;
  for (const match of input.matchAll(SGR)) {
    if (match.index > last) {
      spans.push({...style, text: input.slice(last, match.index)});
    }
    last = match.index + match[0].length;
    const codes = match[1] === '' ? [0] : match[1].split(';').map(Number);
    for (let i = 0; i < codes.length; i += 1) {
      const code = codes[i];
      if (code === 0) {
        style = {};
      } else if (code === 1) {
        style = {...style, bold: true};
      } else if (code === 2) {
        style = {...style, dim: true};
      } else if (code === 22) {
        style = {...style, bold: false, dim: false};
      } else if (code === 39) {
        style = {...style, fg: undefined};
      } else if (code === 49) {
        style = {...style, bg: undefined};
      } else if (code >= 30 && code <= 37) {
        style = {...style, fg: `var(--term-${BASIC[code - 30]})`};
      } else if (code >= 90 && code <= 97) {
        style = {...style, fg: `var(--term-${BASIC[code - 90]})`};
      } else if ((code === 38 || code === 48) && codes[i + 1] === 5) {
        const color = XTERM[codes[i + 2]];
        if (color) {
          style = code === 38 ? {...style, fg: color} : {...style, bg: color};
        }
        i += 2;
      }
    }
  }
  if (last < input.length) {
    spans.push({...style, text: input.slice(last)});
  }
  return spans;
}

export default function Terminal({title, ansi}: {title: ReactNode; ansi: string}): ReactNode {
  return (
    <figure className={styles.terminal}>
      <figcaption className={styles.terminalBar}>{title}</figcaption>
      <pre tabIndex={0}>
        <code>
          {parseAnsi(ansi).map((span, i) =>
            span.fg || span.bg || span.dim || span.bold ? (
              <span
                key={i}
                style={{
                  color: span.fg,
                  background: span.bg,
                  opacity: span.dim ? 0.62 : undefined,
                  fontWeight: span.bold ? 700 : undefined,
                }}>
                {span.text}
              </span>
            ) : (
              <span key={i}>{span.text}</span>
            ),
          )}
        </code>
      </pre>
    </figure>
  );
}
