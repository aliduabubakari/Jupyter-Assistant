import React from 'react';
import { ICell } from '../types/notebook';
import './DiffCell.css';

type ProposedChangeType = 'update' | 'insert' | 'delete' | 'move';

interface ProposedChange {
  type: ProposedChangeType;
  position?: 'before' | 'after';
  anchor_cell_id?: string;
  cell_id?: string;
}

interface DiffCellProps {
  change: ProposedChange;
  oldCell?: ICell;
  newCell?: ICell;
  onAccept: () => void;
  onReject: () => void;
  index: number;
}

const DiffCell: React.FC<DiffCellProps> = ({
  change,
  oldCell,
  newCell,
  onAccept,
  onReject,
  index,
}) => {
  const titleByChangeType: Record<ProposedChangeType, string> = {
    update: 'Modified Cell',
    insert: 'Inserted Cell',
    delete: 'Deleted Cell',
    move: 'Moved Cell',
  };

  const renderDiffContent = () => {
    if (change.type === 'update' && oldCell && newCell) {
      const oldLines = oldCell.source;
      const newLines = newCell.source;
      const maxLines = Math.max(oldLines.length, newLines.length);
      
      return (
        <div className="diff-content diff-update">
          <div className="cell-type-label">
            <span className="cell-index">[{index}]</span>
            {oldCell.cell_type} → {newCell.cell_type}
          </div>
          <div className="diff-lines">
            {Array.from({ length: maxLines }).map((_, i) => (
              <div key={i} className="diff-line">
                {oldLines[i] !== newLines[i] && (
                  <>
                    {oldLines[i] && (
                      <pre className="diff-text diff-old">{oldLines[i]}</pre>
                    )}
                    {newLines[i] && (
                      <pre className="diff-text diff-new">{newLines[i]}</pre>
                    )}
                  </>
                )}
                {oldLines[i] === newLines[i] && (
                  <pre className="diff-text diff-unchanged">{oldLines[i]}</pre>
                )}
              </div>
            ))}
          </div>
        </div>
      );
    }

    if (change.type === 'insert' && newCell) {
      return (
        <div className="diff-content diff-update">
          <div className="cell-type-label">
            <span className="cell-index">[{index}]</span>
            {newCell.cell_type} ({change.position || 'after'} anchor)
          </div>
          <div className="diff-lines">
            {newCell.source.map((line, i) => (
              <div key={i} className="diff-line">
                <pre className="diff-text diff-new">{line}</pre>
              </div>
            ))}
          </div>
        </div>
      );
    }

    if (change.type === 'delete' && oldCell) {
      return (
        <div className="diff-content diff-update">
          <div className="cell-type-label">
            <span className="cell-index">[{index}]</span>
            {oldCell.cell_type}
          </div>
          <div className="diff-lines">
            {oldCell.source.map((line, i) => (
              <div key={i} className="diff-line">
                <pre className="diff-text diff-old">{line}</pre>
              </div>
            ))}
          </div>
        </div>
      );
    }

    if (change.type === 'move' && oldCell) {
      return (
        <div className="diff-content diff-update">
          <div className="cell-type-label">
            <span className="cell-index">[{index}]</span>
            {oldCell.cell_type} moved {change.position || 'after'} anchor
          </div>
          <div className="diff-lines">
            {oldCell.source.slice(0, 5).map((line, i) => (
              <div key={i} className="diff-line">
                <pre className="diff-text diff-unchanged">{line}</pre>
              </div>
            ))}
          </div>
        </div>
      );
    }

    return null;
  };

  return (
    <div className="diff-cell diff-update">
      <div className="diff-header">
        <div className="diff-type">{titleByChangeType[change.type]}</div>
        <div className="diff-actions">
          <button className="diff-action accept" onClick={onAccept}>
            <span className="icon">✓</span>
            Accept
          </button>
          <button className="diff-action reject" onClick={onReject}>
            <span className="icon">✕</span>
            Reject
          </button>
        </div>
      </div>
      {renderDiffContent()}
    </div>
  );
};

export default DiffCell; 
