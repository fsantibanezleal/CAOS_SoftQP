import { Fragment } from 'react';
import './figures.css';

/** Ordered technical stages. Native text layout preserves actual font metrics and full labels. */
export function FlowFigure({ stages, edges, label, tone }: { stages: string[]; edges?: string[]; label: string; tone?: 'accent' | 'good' | 'warn' }) {
  return <div className="template-flow-figure" role="img" aria-label={label} data-flow-figure="" data-tone={tone ?? 'accent'}>
    <div className="template-flow-sequence">
      {stages.map((stage, index) => <Fragment key={index}>
        <div className="template-flow-node" data-flow-node=""><span data-flow-label="">{stage}</span></div>
        {index < stages.length - 1 && <div className="template-flow-edge" aria-hidden="true">
          {edges?.[index] && <span>{edges[index]}</span>}
          <svg viewBox="0 0 32 16" width="32" height="16"><path d="M2 8H29 M22 2L29 8L22 14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"/></svg>
        </div>}
      </Fragment>)}
    </div>
  </div>;
}
