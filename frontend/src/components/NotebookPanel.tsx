import React, { useState, useRef, useEffect } from 'react';
import { v4 as uuidv4 } from 'uuid';
import Cell from './Cell';
import { ICell, INotebook } from '../types/notebook';
import { websocketService } from '../services/websocket';
import './NotebookPanel.css';
import DiffCell from './DiffCell';
import ChangesSummary from './ChangesSummary';

interface NotebookPanelProps {
  selectcells: ICell[];
  setselectcells: React.Dispatch<React.SetStateAction<ICell[]>>;
}

interface NotebookDoc {
  cells: unknown[];
  metadata?: Record<string, unknown> | null;
}

type ProposedChangeType = 'update' | 'insert' | 'delete' | 'move';

interface ProposedChangeBase {
  id: string;
  status: 'pending' | 'accepted' | 'rejected';
  type: ProposedChangeType;
  index?: number;
}

interface UpdateChange extends ProposedChangeBase {
  type: 'update';
  cell_id: string;
  new_content: string[] | string;
  old_content?: string[] | string;
  cell_type?: 'code' | 'markdown';
}

interface InsertChange extends ProposedChangeBase {
  type: 'insert';
  cell_id: string;
  anchor_cell_id: string;
  position: 'before' | 'after';
  new_content?: string[] | string;
  cell_type?: 'code' | 'markdown';
  new_cell?: Partial<ICell>;
}

interface DeleteChange extends ProposedChangeBase {
  type: 'delete';
  cell_id: string;
  old_cell?: ICell;
  old_content?: string[] | string;
  cell_type?: 'code' | 'markdown';
}

interface MoveChange extends ProposedChangeBase {
  type: 'move';
  cell_id: string;
  anchor_cell_id: string;
  position: 'before' | 'after';
}

type ProposedChange = UpdateChange | InsertChange | DeleteChange | MoveChange;

const NotebookPanel: React.FC<NotebookPanelProps> = ({ selectcells, setselectcells }) => {
  const [cells, setCells] = useState<ICell[]>([]);
  const [currentFileName, setCurrentFileName] = useState<string | null>(null);
  const [isDirty, setIsDirty] = useState(false);
  const [proposedChanges, setProposedChanges] = useState<ProposedChange[]>([]);
  const [metadata, setMetadata] = useState<Record<string, unknown> | null>(null);

  // Hidden file input ref — works on HTTP, all browsers
  const fileInputRef = useRef<HTMLInputElement>(null);

  // ----------------------------
  // Cross-browser file reading
  // ----------------------------
  const readFileAsText = async (file: File): Promise<string> => {
    // Modern browsers
    const withText = file as File & { text?: () => Promise<string> };
    if (typeof withText.text === 'function') {
      return await withText.text();
    }

    // Fallback for older Safari / edge cases
    return await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onerror = () => reject(reader.error);
      reader.onload = () => resolve(String(reader.result ?? ''));
      reader.readAsText(file);
    });
  };

  const stripUtf8Bom = (text: string) => {
    // Remove BOM if present
    return text.replace(/^\uFEFF/, '');
  };

  const isIpynbFileName = (name: string) => {
    // Case-insensitive extension check
    return name.toLowerCase().endsWith('.ipynb');
  };

  const normalizeSource = (content: string[] | string | undefined): string[] => {
    if (Array.isArray(content)) {
      return content.map(line => String(line));
    }
    if (typeof content === 'string') {
      return [content];
    }
    return [''];
  };

  const normalizeNotebookCell = (cell: unknown): ICell => {
    const record = (cell && typeof cell === 'object' ? cell : {}) as Partial<ICell>;
    return {
      id: record.id || uuidv4(),
      cell_type: record.cell_type === 'markdown' ? 'markdown' : 'code',
      source: normalizeSource(record.source),
      outputs: Array.isArray(record.outputs) ? record.outputs : [],
      execution_count: record.execution_count ?? null,
      metadata: record.metadata ?? {},
    };
  };

  const applySingleChange = (inputCells: ICell[], change: ProposedChange): ICell[] => {
    const updatedCells = [...inputCells];

    if (change.type === 'update') {
      const targetIndex = updatedCells.findIndex(cell => cell.id === change.cell_id);
      if (targetIndex < 0) return updatedCells;
      updatedCells[targetIndex] = {
        ...updatedCells[targetIndex],
        source: normalizeSource(change.new_content),
        cell_type: change.cell_type || updatedCells[targetIndex].cell_type,
      };
      return updatedCells;
    }

    if (change.type === 'insert') {
      const anchorIndex = updatedCells.findIndex(cell => cell.id === change.anchor_cell_id);
      const insertIndex = anchorIndex < 0
        ? updatedCells.length
        : change.position === 'before'
          ? anchorIndex
          : anchorIndex + 1;

      const newCell = change.new_cell
        ? normalizeNotebookCell(change.new_cell)
        : {
            id: change.cell_id || uuidv4(),
            cell_type: change.cell_type || 'code',
            source: normalizeSource(change.new_content),
            outputs: [],
            execution_count: null,
            metadata: {},
          };

      newCell.id = change.cell_id || newCell.id || uuidv4();
      return [
        ...updatedCells.slice(0, insertIndex),
        newCell,
        ...updatedCells.slice(insertIndex),
      ];
    }

    if (change.type === 'delete') {
      const targetIndex = updatedCells.findIndex(cell => cell.id === change.cell_id);
      if (targetIndex < 0) return updatedCells;
      updatedCells.splice(targetIndex, 1);
      return updatedCells;
    }

    if (change.type === 'move') {
      const fromIndex = updatedCells.findIndex(cell => cell.id === change.cell_id);
      const anchorIndex = updatedCells.findIndex(cell => cell.id === change.anchor_cell_id);
      if (fromIndex < 0 || anchorIndex < 0 || change.cell_id === change.anchor_cell_id) {
        return updatedCells;
      }

      const [cellToMove] = updatedCells.splice(fromIndex, 1);
      const nextAnchorIndex = updatedCells.findIndex(cell => cell.id === change.anchor_cell_id);
      if (nextAnchorIndex < 0) {
        updatedCells.push(cellToMove);
        return updatedCells;
      }
      const nextIndex = change.position === 'before' ? nextAnchorIndex : nextAnchorIndex + 1;
      updatedCells.splice(nextIndex, 0, cellToMove);
      return updatedCells;
    }

    return updatedCells;
  };

  // Handle keyboard shortcuts
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.altKey) {
        switch (event.key.toLowerCase()) {
          case 'a':
            event.preventDefault();
            handleAcceptAll();
            break;
          case 'r':
            event.preventDefault();
            handleRejectAll();
            break;
          case 's':
            event.preventDefault();
            handleSave();
            break;
        }
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [proposedChanges, cells, isDirty, currentFileName, metadata]); // eslint-disable-line react-hooks/exhaustive-deps

  // Handle file change notifications and proposed changes from backend
  useEffect(() => {
    const handleMessage = async (message: unknown) => {
      if (!message || typeof message !== 'object') return;
      const payload = message as { type?: string; content?: string; changes?: unknown[] };

      if (payload.type === 'file_change') {
        try {
          const notebook = JSON.parse(payload.content || '') as NotebookDoc;
          if (notebook.cells) {
            const notebookWithIds = notebook.cells.map(cell => normalizeNotebookCell(cell));
            setCells(notebookWithIds);
            setProposedChanges([]);
            setIsDirty(false);
          }
        } catch (error) {
          console.error('Error processing file change:', error);
        }
      } else if (payload.type === 'propose_changes') {
        const rawChanges = Array.isArray(payload.changes) ? payload.changes : [];
        const changesWithIds: ProposedChange[] = rawChanges.map((change) => ({
          ...change,
          id: uuidv4(),
          status: 'pending',
        })) as ProposedChange[];
        setProposedChanges(prev => [...prev, ...changesWithIds]);
      }
    };

    websocketService.addMessageHandler(handleMessage);
    return () => websocketService.removeMessageHandler(handleMessage);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // -------------------------------------------------
  // Core notebook loader — shared by click and drag
  // -------------------------------------------------
  const loadNotebookFromFile = async (file: File) => {
    try {
      if (!isIpynbFileName(file.name)) {
        alert('Please select a valid Jupyter notebook file (.ipynb)');
        return;
      }

      const rawText = await readFileAsText(file);
      const text = stripUtf8Bom(rawText);

      let notebook: NotebookDoc;
      try {
        notebook = JSON.parse(text) as NotebookDoc;
      } catch (parseErr) {
        console.error('JSON.parse failed:', parseErr);
        throw new Error('Failed to parse JSON. This file is not valid JSON.');
      }

      if (!notebook || typeof notebook !== 'object') {
        throw new Error('Invalid notebook: content is not an object.');
      }

      if (!Array.isArray(notebook.cells)) {
        throw new Error('Invalid notebook format: `cells` is missing or not an array.');
      }

      const notebookWithIds = notebook.cells.map((cell) => normalizeNotebookCell(cell));
      const notebookToSync = {
        ...notebook,
        cells: notebookWithIds,
      };

      // Notify backend (send normalized notebook with stable IDs)
      await websocketService.send({
        type: 'notebook_opened',
        path: file.name,
        content: JSON.stringify(notebookToSync),
        timestamp: new Date().toISOString(),
      });

      setCells(notebookWithIds);
      setMetadata(notebook.metadata ?? null);
      setCurrentFileName(file.name);
      setIsDirty(false);
      setProposedChanges([]);

      console.log('Notebook loaded successfully:', file.name);
    } catch (error: unknown) {
      console.error('Error reading notebook file:', error);

      // More informative error for debugging across browsers
      const err = error as { message?: string };
      const detail =
        err?.message ? `\n\nDetails: ${err.message}` : '';

      alert(
        "Failed to open notebook.\n" +
          "Make sure it's a valid .ipynb (JSON) file.\n" +
          "If you're on Safari, try updating Safari or use Chrome.\n" +
          detail
      );
    }
  };

  // -------------------------------------------------
  // Open via button click → hidden <input type="file">
  // -------------------------------------------------
  const handleFileOpen = () => {
    fileInputRef.current?.click();
  };

  const handleFileInputChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    await loadNotebookFromFile(file);
    // Reset input so the same file can be re-opened if needed
    event.target.value = '';
  };

  // -------------------------------------------------
  // Save — downloads the file (browser download)
  // -------------------------------------------------
  const handleSave = async () => {
    try {
      const notebookToSave: INotebook = {
        cells: cells.map(({ id, cell_type, source, outputs, metadata }) => ({
          id,
          cell_type,
          source,
          outputs,
          metadata,
        })),
        // Fix: don't nest metadata inside { metadata }
        metadata: metadata ?? {},
        nbformat: 4,
        nbformat_minor: 4,
      };

      const notebookContent = JSON.stringify(notebookToSave, null, 2);

      // Trigger browser download
      const blob = new Blob([notebookContent], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = currentFileName || 'notebook.ipynb';
      a.click();
      URL.revokeObjectURL(url);

      // Notify backend
      await websocketService.send({
        type: 'notebook_updated',
        path: currentFileName || 'notebook.ipynb',
        content: JSON.stringify(notebookToSave),
        timestamp: new Date().toISOString(),
      });

      setIsDirty(false);
    } catch (error) {
      console.error('Error saving notebook:', error);
      alert('Failed to save notebook. Please try again.');
    }
  };

  // -------------------------------------------------
  // Drag and drop
  // -------------------------------------------------
  const handleDrop = async (event: React.DragEvent) => {
    event.preventDefault();
    event.stopPropagation();

    const file = event.dataTransfer.files?.[0];
    if (file) {
      await loadNotebookFromFile(file);
    }
  };

  const handleDragOver = (event: React.DragEvent) => {
    event.preventDefault();
    event.stopPropagation();
  };

  // -------------------------------------------------
  // Cell operations (unchanged)
  // -------------------------------------------------
  const handleCellChange = (id: string, source: string[]) => {
    setCells(cells.map(cell => (cell.id === id ? { ...cell, source } : cell)));
    setIsDirty(true);
  };

  const handleCellTypeChange = (id: string, cell_type: 'code' | 'markdown') => {
    setCells(cells.map(cell => (cell.id === id ? { ...cell, cell_type } : cell)));
    setIsDirty(true);
  };

  const deleteCell = async (id: string) => {
    const confirmed = window.confirm('Are you sure you want to delete this cell?');
    if (!confirmed) return;

    setCells(cells.filter(cell => cell.id !== id));
    setIsDirty(true);
  };

  const toggleCellSelection = (id: string, index: number) => {
    setselectcells((prev: ICell[]) => {
      const newSelection = prev.filter(cell => cell.id !== id);
      if (newSelection.length === prev.length) {
        const selectedCell = cells.find(cell => cell.id === id);
        if (selectedCell) {
          newSelection.push({ ...selectedCell, index });
        }
      }
      return newSelection;
    });
  };

  const handleAcceptChange = async (changeId: string) => {
    const targetChange = proposedChanges.find(change => change.id === changeId);
    if (!targetChange) return;

    setCells(prev => applySingleChange(prev, targetChange));
    setIsDirty(true);

    setProposedChanges(prev => prev.filter(change => change.id !== changeId));

    websocketService.send({
      type: 'change_accepted',
      changeId,
      timestamp: new Date().toISOString(),
    });
  };

  const handleRejectChange = (changeId: string) => {
    setProposedChanges(prev => prev.filter(change => change.id !== changeId));
    websocketService.send({
      type: 'change_rejected',
      changeId,
      timestamp: new Date().toISOString(),
    });
  };

  const handleAcceptAll = () => {
    const pendingChanges = proposedChanges.filter(change => change.status === 'pending');
    if (pendingChanges.length === 0) return;
    setCells(prev => pendingChanges.reduce((acc, change) => applySingleChange(acc, change), prev));
    setIsDirty(true);
    setProposedChanges([]);
  };

  const handleRejectAll = () => {
    const pendingChanges = proposedChanges.filter(change => change.status === 'pending');
    pendingChanges.forEach(change => handleRejectChange(change.id));
  };

  const addCell = async (index: number, position: 'above' | 'below') => {
    const newCell: ICell = {
      id: uuidv4(),
      cell_type: 'code',
      source: [''],
      outputs: [],
    };

    const newIndex = position === 'above' ? index : index + 1;
    const updatedCells = [...cells.slice(0, newIndex), newCell, ...cells.slice(newIndex)];

    setCells(updatedCells);
    setIsDirty(true);
  };

  const getPendingChangeForCell = (cellId: string): ProposedChange | undefined => {
    return proposedChanges.find(
      change =>
        change.status === 'pending' &&
        (change.type === 'update' || change.type === 'delete' || change.type === 'move') &&
        (change as UpdateChange | DeleteChange | MoveChange).cell_id === cellId
    );
  };

  const getPendingInserts = (anchorCellId: string, position: 'before' | 'after'): InsertChange[] => {
    return proposedChanges.filter(
      change =>
        change.status === 'pending' &&
        change.type === 'insert' &&
        change.anchor_cell_id === anchorCellId &&
        change.position === position
    ) as InsertChange[];
  };

  const orphanInserts = proposedChanges.filter(
    change =>
      change.status === 'pending' &&
      change.type === 'insert' &&
      !cells.some(cell => cell.id === change.anchor_cell_id)
  ) as InsertChange[];

  return (
    <div className="notebook-panel" onDrop={handleDrop} onDragOver={handleDragOver}>
      {/* Hidden file input — cross browser */}
      <input
        ref={fileInputRef}
        type="file"
        accept=".ipynb,application/json"
        style={{ display: 'none' }}
        onChange={handleFileInputChange}
      />

      <div className="notebook-toolbar">
        <button className="save-button" onClick={handleSave} disabled={!isDirty}>
          {isDirty ? 'Save Changes' : 'Saved'}
        </button>
        <button onClick={handleFileOpen} className="toolbar-button">
          Open
        </button>
        {currentFileName && <span className="current-file-name">{currentFileName}</span>}
      </div>

      {proposedChanges.length > 0 && (
        <ChangesSummary
          changes={proposedChanges}
          onAcceptAll={handleAcceptAll}
          onRejectAll={handleRejectAll}
        />
      )}

      <div className="notebook-content">
        {orphanInserts.map((change) => (
          <DiffCell
            key={change.id}
            change={change}
            index={change.index ?? 0}
            oldCell={undefined}
            newCell={normalizeNotebookCell(change.new_cell || {
              id: change.cell_id,
              cell_type: change.cell_type || 'code',
              source: normalizeSource(change.new_content),
            })}
            onAccept={() => handleAcceptChange(change.id)}
            onReject={() => handleRejectChange(change.id)}
          />
        ))}
        {cells.map((cell, index) => {
          const beforeInserts = getPendingInserts(cell.id, 'before');
          const afterInserts = getPendingInserts(cell.id, 'after');
          const pendingChange = getPendingChangeForCell(cell.id);

          return (
            <React.Fragment key={cell.id}>
              {beforeInserts.map((change) => (
                <DiffCell
                  key={change.id}
                  change={change}
                  index={index}
                  oldCell={undefined}
                  newCell={normalizeNotebookCell(change.new_cell || {
                    id: change.cell_id,
                    cell_type: change.cell_type || 'code',
                    source: normalizeSource(change.new_content),
                  })}
                  onAccept={() => handleAcceptChange(change.id)}
                  onReject={() => handleRejectChange(change.id)}
                />
              ))}

              {pendingChange ? (
                <DiffCell
                  key={pendingChange.id}
                  change={pendingChange}
                  oldCell={cell}
                  newCell={
                    pendingChange.type === 'update'
                      ? {
                          ...cell,
                          cell_type: pendingChange.cell_type || cell.cell_type,
                          source: normalizeSource(pendingChange.new_content),
                        }
                      : undefined
                  }
                  index={index}
                  onAccept={() => handleAcceptChange(pendingChange.id)}
                  onReject={() => handleRejectChange(pendingChange.id)}
                />
              ) : (
                <Cell
                  cell={cell}
                  index={index}
                  onChange={source => handleCellChange(cell.id, source)}
                  onTypeChange={type => handleCellTypeChange(cell.id, type)}
                  onDelete={() => deleteCell(cell.id)}
                  isSelected={selectcells.map(sc => sc.id).includes(cell.id)}
                  onSelect={() => toggleCellSelection(cell.id, index)}
                  onAddAbove={() => addCell(index, 'above')}
                  onAddBelow={() => addCell(index, 'below')}
                />
              )}

              {afterInserts.map((change) => (
                <DiffCell
                  key={change.id}
                  change={change}
                  index={index}
                  oldCell={undefined}
                  newCell={normalizeNotebookCell(change.new_cell || {
                    id: change.cell_id,
                    cell_type: change.cell_type || 'code',
                    source: normalizeSource(change.new_content),
                  })}
                  onAccept={() => handleAcceptChange(change.id)}
                  onReject={() => handleRejectChange(change.id)}
                />
              ))}
            </React.Fragment>
          );
        })}
      </div>
    </div>
  );
};

NotebookPanel.displayName = 'NotebookPanel';
export default NotebookPanel;
