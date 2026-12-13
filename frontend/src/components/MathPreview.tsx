import { useEffect, useRef } from "react";
import renderMathInElement from "katex/contrib/auto-render";
import "katex/dist/katex.min.css";
import { cn } from "@/lib/utils";

// Math delimiters KaTeX should look for (longest first, so "$$" wins over "$").
const DELIMITERS = [
  { left: "$$", right: "$$", display: true },
  { left: "\\[", right: "\\]", display: true },
  { left: "\\(", right: "\\)", display: false },
  { left: "$", right: "$", display: false },
  ...["equation", "equation*", "align", "align*", "gather", "gather*"].map(
    (env) => ({
      left: `\\begin{${env}}`,
      right: `\\end{${env}}`,
      display: true,
    }),
  ),
];

// Commands from our LaTeX preamble (physics package) that KaTeX doesn't know.
const MACROS = {
  "\\abs": "\\left|#1\\right|",
  "\\norm": "\\left\\|#1\\right\\|",
};

const COMMENT_RE = /(?<!\\)%.*$/gm;

/** Render one step of text-with-math LaTeX in the browser, instantly, with KaTeX. */
export function MathPreview({
  latex,
  className,
}: {
  latex: string;
  className?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.textContent = latex.replace(COMMENT_RE, "").trim();
    renderMathInElement(el, {
      delimiters: DELIMITERS,
      macros: { ...MACROS },
      throwOnError: false, // show broken LaTeX in red instead of crashing
    });
  }, [latex]);

  return (
    <div ref={ref} className={cn("whitespace-pre-wrap text-sm", className)} />
  );
}
