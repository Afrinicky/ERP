/**
 * The document viewer: where every quotation, invoice, waybill and receipt is read.
 *
 * A document used to be handed to ``window.open``. In a browser that is a new tab; in
 * the application window there is no new tab to open, so the operator saw nothing at
 * all and had no way to print what the service had just produced. The document is now
 * shown in the window it was asked for, with the three things anyone wants of a
 * document in front of them: read it, print it, keep a copy of it.
 *
 * In the application window a fourth is offered — hand it to the computer — because
 * the system's own viewer is where printing is most certain to work, and it leaves a
 * file on disk that can be attached to an e-mail afterwards.
 */

import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';

import { inApplicationWindow, openOutsideTheWindow } from '@/api/client';
import { Alert, Button, Dialog, useToast } from '@/components/primitives';

interface Paper {
  /** An object URL holding the bytes the service returned. */
  url: string;
  /** What the document is called, without an extension: a number, usually. */
  name: string;
}

const ShowPaper = createContext<((paper: Paper) => void) | null>(null);

/** Show a document that has already been fetched. */
export function usePaper(): (paper: Paper) => void {
  const show = useContext(ShowPaper);
  if (!show) throw new Error('A document can only be shown inside the application shell.');
  return show;
}

export function PaperProvider({ children }: { children: ReactNode }) {
  const [paper, setPaper] = useState<Paper | null>(null);

  const show = useCallback((next: Paper) => {
    setPaper((current) => {
      if (current) URL.revokeObjectURL(current.url);
      return next;
    });
  }, []);

  const close = useCallback(() => {
    setPaper((current) => {
      if (current) URL.revokeObjectURL(current.url);
      return null;
    });
  }, []);

  return (
    <ShowPaper.Provider value={show}>
      {children}
      {paper ? <PaperDialog paper={paper} onClose={close} /> : null}
    </ShowPaper.Provider>
  );
}

function PaperDialog({ paper, onClose }: { paper: Paper; onClose: () => void }) {
  const toast = useToast();
  const frame = useRef<HTMLIFrameElement>(null);
  const [unprintable, setUnprintable] = useState(false);
  const [handing, setHanding] = useState(false);
  const filename = `${paper.name}.pdf`;

  /* Nothing is left holding the bytes once the viewer closes. */
  useEffect(() => () => setUnprintable(false), [paper.url]);

  const print = () => {
    const view = frame.current?.contentWindow;
    if (!view) {
      setUnprintable(true);
      return;
    }
    try {
      view.focus();
      view.print();
    } catch {
      setUnprintable(true);
    }
  };

  const handOver = async () => {
    setHanding(true);
    try {
      const written = await openOutsideTheWindow(paper.url, filename);
      if (written) toast.show('success', `${filename} opened from ${written}.`);
      else setUnprintable(true);
    } catch {
      toast.show('error', 'The document could not be handed to the computer.');
    } finally {
      setHanding(false);
    }
  };

  return (
    <Dialog
      size="xl"
      title={paper.name}
      onClose={onClose}
      footer={
        <>
          <a className="button button--secondary" href={paper.url} download={filename}>
            Save a copy
          </a>
          {inApplicationWindow() ? (
            <Button tone="secondary" busy={handing} onClick={() => void handOver()}>
              Open outside the window
            </Button>
          ) : null}
          <Button tone="primary" onClick={print}>
            Print
          </Button>
        </>
      }
    >
      <div className="paper">
        {unprintable ? (
          <Alert tone="warning" title="This window could not start the printer">
            Save a copy, or open the document outside the window, and print it from
            there.
          </Alert>
        ) : null}
        <iframe className="paper__frame" src={paper.url} title={paper.name} />
        <p className="paper__note">
          Printed from the service’s own rendering: what is shown here is what the
          customer receives.
        </p>
      </div>
    </Dialog>
  );
}
