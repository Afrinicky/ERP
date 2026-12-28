/**
 * How large documents print and how far apart their parts stand, for every document the
 * business issues, beside a sample drawn as the values change.
 */

import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { BusinessPreferences, DocumentLayout } from '@/api/types';
import { Button, Card, Select, Skeleton, Switch, useToast } from '@/components/primitives';
import { describe } from '@/lib/errors';
import { useSession } from '@/lib/session';

const STANDARD: DocumentLayout = {
  text_size: '10.5',
  section_spacing: '6',
  signature_height: '20',
  signature_gap: '16',
  signature_space: '12',
};

const CONTROLS: {
  key: keyof DocumentLayout;
  label: string;
  unit: string;
  min: number;
  max: number;
  step: number;
}[] = [
  { key: 'text_size', label: 'Text size', unit: 'pt', min: 8, max: 14, step: 0.5 },
  { key: 'section_spacing', label: 'Spacing between sections', unit: 'mm', min: 2, max: 15, step: 1 },
  { key: 'signature_height', label: 'Signature size', unit: 'mm', min: 8, max: 45, step: 1 },
  { key: 'signature_gap', label: 'Space between signatures', unit: 'mm', min: 5, max: 60, step: 1 },
  { key: 'signature_space', label: 'Space above signatures', unit: 'mm', min: 4, max: 60, step: 1 },
];

/** The width of an A4 sheet in CSS pixels: the sample is drawn at it, then scaled to fit. */
const SHEET = 794;

export function LayoutSettings() {
  const { can } = useSession();
  const client = useQueryClient();
  const toast = useToast();
  const editable = can('template.manage') && can('business.manage');

  const saved = useQuery({ queryKey: ['documents', 'layout'], queryFn: api.documents.layout });
  const types = useQuery({ queryKey: ['documents', 'types'], queryFn: () => api.documents.types() });
  const [draft, setDraft] = useState<DocumentLayout | null>(null);
  const [chosen, setChosen] = useState('');

  const current = draft ?? saved.data ?? null;
  const settled = useSettled(current, 350);
  const sheets = (types.data ?? []).filter((item) => !item.page_format.startsWith('roll'));
  const typeId =
    chosen || (sheets.find((item) => item.kind === 'waybill') ?? sheets[0])?.id || '';

  const sample = useQuery({
    queryKey: ['documents', 'layout-preview', typeId, settled],
    queryFn: () => api.documents.previewLayout(typeId, settled!),
    enabled: Boolean(typeId && settled),
    placeholderData: (previous) => previous,
  });

  const save = useMutation({
    mutationFn: () => api.documents.setLayout(current!),
    onSuccess: (next) => {
      client.setQueryData(['documents', 'layout'], next);
      setDraft(null);
      toast.show('success', 'Saved.');
    },
    onError: (error) => toast.show('error', describe(error).message),
  });

  return (
    <div className="document-layout">
      <div className="stack gap-5">
        <Card
          title="Size and spacing"
          footer={
            editable ? (
              <>
                <Button tone="plain" onClick={() => setDraft(STANDARD)}>
                  Standard sizes
                </Button>
                <div className="grow" />
                {draft ? (
                  <Button tone="plain" onClick={() => setDraft(null)}>
                    Discard
                  </Button>
                ) : null}
                <Button
                  tone="primary"
                  busy={save.isPending}
                  disabled={!draft}
                  onClick={() => save.mutate()}
                >
                  Save
                </Button>
              </>
            ) : undefined
          }
        >
          {current ? (
            <div className="stack gap-4">
              {CONTROLS.map((control) => (
                <div key={control.key} className="stack gap-1">
                  <div className="row row--between">
                    <label className="label" htmlFor={`layout-${control.key}`}>
                      {control.label}
                    </label>
                    <span className="numeric">
                      {Number(current[control.key])} {control.unit}
                    </span>
                  </div>
                  <input
                    id={`layout-${control.key}`}
                    className="slider"
                    type="range"
                    min={control.min}
                    max={control.max}
                    step={control.step}
                    disabled={!editable}
                    value={Number(current[control.key])}
                    onChange={(event) =>
                      setDraft({ ...current, [control.key]: event.target.value })
                    }
                  />
                </div>
              ))}
            </div>
          ) : (
            <Skeleton rows={5} />
          )}
        </Card>
        <Signing editable={editable} />
      </div>

      <Card
        title="Preview"
        flush
        actions={
          <Select
            aria-label="Document"
            value={typeId}
            onChange={(event) => setChosen(event.target.value)}
          >
            {sheets.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </Select>
        }
      >
        {sample.data ? (
          <Sheet markup={sample.data} />
        ) : (
          <div style={{ padding: 'var(--space-4)' }}>
            <Skeleton rows={8} />
          </div>
        )}
      </Card>
    </div>
  );
}

function Signing({ editable }: { editable: boolean }) {
  const client = useQueryClient();
  const toast = useToast();
  const preferences = useQuery({ queryKey: ['preferences'], queryFn: api.business.preferences });
  const save = useMutation({
    mutationFn: (changes: Partial<BusinessPreferences>) => api.business.setPreferences(changes),
    onSuccess: (next) => {
      client.setQueryData(['preferences'], next);
      void client.invalidateQueries({ queryKey: ['documents', 'layout-preview'] });
    },
    onError: (error) => toast.show('error', describe(error).message),
  });
  const current = preferences.data;
  return (
    <Card title="Authorisation">
      {current ? (
        <div className="stack gap-3">
          <Switch
            label="Show Prepared by"
            checked={current.show_prepared_by}
            disabled={!editable || save.isPending}
            onChange={(checked) => save.mutate({ show_prepared_by: checked })}
          />
          <Switch
            label="Require a signature to issue documents"
            checked={current.require_signature}
            disabled={!editable || save.isPending}
            onChange={(checked) => save.mutate({ require_signature: checked })}
          />
        </div>
      ) : (
        <Skeleton rows={2} />
      )}
    </Card>
  );
}

/** The sample at the size of a sheet of paper, scaled down to the room there is. */
function Sheet({ markup }: { markup: string }) {
  const holder = useRef<HTMLDivElement>(null);
  const [scale, setScale] = useState(1);
  useEffect(() => {
    const element = holder.current;
    if (!element) return undefined;
    const fit = () => setScale(Math.min(1, element.clientWidth / SHEET));
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  /* A sheet at least; on screen a second page follows on beneath the first. */
  const [height, setHeight] = useState(Math.round(SHEET * 1.4143));
  return (
    <div ref={holder} className="document-sheet" style={{ height: height * scale }}>
      <iframe
        title="Document preview"
        srcDoc={markup}
        onLoad={(event) => {
          const page = event.currentTarget.contentDocument?.documentElement;
          if (page) setHeight(Math.max(Math.round(SHEET * 1.4143), page.scrollHeight));
        }}
        style={{ width: SHEET, height, transform: `scale(${scale})` }}
      />
    </div>
  );
}

/** The value once it has stopped changing, so a drag draws one sample rather than fifty. */
function useSettled<T>(value: T, delay: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(value), delay);
    return () => window.clearTimeout(timer);
  }, [value, delay]);
  return settled;
}
