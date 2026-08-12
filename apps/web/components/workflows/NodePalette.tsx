'use client';

import { NODE_TYPES, type NodeType } from '@/lib/workflow/graph';

interface Props {
  onAdd: (type: NodeType) => void;
  /** Node types already present that may only appear once. */
  present: Set<string>;
}

/**
 * The palette is buttons rather than drag sources so the whole editor is
 * usable from the keyboard; new nodes land in free space on the canvas.
 */
export function NodePalette({ onAdd, present }: Props) {
  return (
    <div className="palette">
      <h3 className="subheading">Add a node</h3>
      <ul className="palette-list">
        {NODE_TYPES.map((spec) => {
          const disabled = Boolean(spec.unique && present.has(spec.type));
          return (
            <li key={spec.type}>
              <button
                type="button"
                className="palette-button"
                onClick={() => onAdd(spec.type)}
                disabled={disabled}
                title={disabled ? `A workflow may only have one ${spec.label}.` : spec.description}
              >
                <span className="palette-label">{spec.label}</span>
                <span className="palette-description">{spec.description}</span>
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
