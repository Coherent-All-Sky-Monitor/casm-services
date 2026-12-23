import type { ReactNode } from "react";

export interface PanelProps {
  title: string;
  children: ReactNode;
}

/** A plain panel with a muted 12 px title above its content (frontend/DESIGN.md). The
 * Visibilities and Search tabs use it wherever the SNAPs-specific SpectrumPanel
 * shape does not apply. */
export default function Panel({ title, children }: PanelProps) {
  return (
    <div className="panel-plain">
      <div className="panel-plain__title">{title}</div>
      {children}
    </div>
  );
}
