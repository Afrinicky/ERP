/**
 * The signed-in user's own profile: the designation and signature printed in the
 * authorisation block of every document they issue.
 */

import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { Profile } from '@/api/types';
import { Alert, Button, Dialog, Field, Skeleton, TextInput, useToast } from '@/components/primitives';
import { describe } from '@/lib/errors';

const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp'];
const MAXIMUM_BYTES = 1024 * 1024;

async function base64Of(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = '';
  for (let start = 0; start < bytes.length; start += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(start, start + 0x8000));
  }
  return btoa(binary);
}

export function ProfileDialog({ onClose }: { onClose: () => void }) {
  const client = useQueryClient();
  const toast = useToast();
  const picker = useRef<HTMLInputElement>(null);
  const profile = useQuery({ queryKey: ['profile'], queryFn: api.session.profile });
  const [designation, setDesignation] = useState('');
  const [problem, setProblem] = useState<string | null>(null);

  /* Filled once, when the profile arrives: a signature saved later leaves what is typed. */
  const filled = useRef(false);
  useEffect(() => {
    if (!profile.data || filled.current) return;
    filled.current = true;
    setDesignation(profile.data.designation ?? '');
  }, [profile.data]);

  const stored = (saved: Profile) => {
    client.setQueryData(['profile'], saved);
    setProblem(null);
  };
  const failed = (error: unknown) => setProblem(describe(error).message);

  const upload = useMutation({
    mutationFn: async (file: File) => api.session.setSignature(file.type, await base64Of(file)),
    onSuccess: stored,
    onError: failed,
  });
  const remove = useMutation({
    mutationFn: api.session.removeSignature,
    onSuccess: stored,
    onError: failed,
  });
  const save = useMutation({
    mutationFn: () => api.session.setDesignation(designation.trim() || null),
    onSuccess: (saved) => {
      stored(saved);
      toast.show('success', 'Saved.');
      onClose();
    },
    onError: failed,
  });

  const choose = (file: File | undefined) => {
    if (!file) return;
    if (!IMAGE_TYPES.includes(file.type)) {
      setProblem('Choose a PNG, JPEG or WebP image.');
      return;
    }
    if (file.size > MAXIMUM_BYTES) {
      setProblem('The image must be 1 MB or smaller.');
      return;
    }
    upload.mutate(file);
  };

  const signature = profile.data?.signature ?? null;

  return (
    <Dialog
      title="My profile"
      size="sm"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button tone="primary" busy={save.isPending} disabled={!profile.data} onClick={() => save.mutate()}>
            Save
          </Button>
        </>
      }
    >
      {profile.data ? (
        <div className="stack gap-4">
          {problem ? <Alert tone="error">{problem}</Alert> : null}
          <Field label="Name">
            {(id) => <TextInput id={id} value={profile.data.full_name} disabled />}
          </Field>
          <Field label="Designation" optional>
            {(id) => (
              <TextInput
                id={id}
                value={designation}
                maxLength={120}
                placeholder="Managing Director"
                onChange={(event) => setDesignation(event.target.value)}
              />
            )}
          </Field>
          <div className="stack gap-2">
            <span className="field__label">Signature</span>
            <div className="profile-signature">
              {signature ? <img src={signature} alt="Your signature" /> : <span>None</span>}
            </div>
            <div className="row gap-2">
              <Button size="compact" busy={upload.isPending} onClick={() => picker.current?.click()}>
                {signature ? 'Replace' : 'Upload'}
              </Button>
              {signature ? (
                <Button size="compact" busy={remove.isPending} onClick={() => remove.mutate()}>
                  Remove
                </Button>
              ) : null}
            </div>
            <input
              ref={picker}
              type="file"
              accept={IMAGE_TYPES.join(',')}
              hidden
              onChange={(event) => {
                choose(event.target.files?.[0]);
                event.target.value = '';
              }}
            />
          </div>
        </div>
      ) : (
        <Skeleton rows={3} />
      )}
    </Dialog>
  );
}
