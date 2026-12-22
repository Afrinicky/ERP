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

export async function base64Of(file: File): Promise<string> {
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
          <SignatureEditor
            signature={signature}
            uploading={upload.isPending}
            removing={remove.isPending}
            onChoose={(file) => upload.mutate(file)}
            onRemove={() => remove.mutate()}
            onProblem={setProblem}
          />
        </div>
      ) : (
        <Skeleton rows={3} />
      )}
    </Dialog>
  );
}

/**
 * The signature image a person authorises documents with: shown, uploaded, replaced or
 * removed. Used for one's own profile and, by whoever manages users, for someone else.
 */
export function SignatureEditor({
  signature,
  uploading,
  removing,
  onChoose,
  onRemove,
  onProblem,
}: {
  signature: string | null;
  uploading: boolean;
  removing: boolean;
  onChoose: (file: File) => void;
  onRemove: () => void;
  onProblem: (message: string) => void;
}) {
  const picker = useRef<HTMLInputElement>(null);
  const choose = (file: File | undefined) => {
    if (!file) return;
    if (!IMAGE_TYPES.includes(file.type)) {
      onProblem('Choose a PNG, JPEG or WebP image.');
      return;
    }
    if (file.size > MAXIMUM_BYTES) {
      onProblem('The image must be 1 MB or smaller.');
      return;
    }
    onChoose(file);
  };
  return (
    <div className="stack gap-2">
      <span className="field__label">Signature</span>
      <div className="profile-signature">
        {signature ? <img src={signature} alt="Signature" /> : <span>None</span>}
      </div>
      <div className="row gap-2">
        <Button size="compact" busy={uploading} onClick={() => picker.current?.click()}>
          {signature ? 'Replace' : 'Upload'}
        </Button>
        {signature ? (
          <Button size="compact" busy={removing} onClick={onRemove}>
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
  );
}

/** Someone else's signature, added on their behalf by whoever manages users. */
export function UserSignatureDialog({
  userId,
  name,
  onClose,
}: {
  userId: string;
  name: string;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const key = ['users', userId, 'signature'];
  const current = useQuery({ queryKey: key, queryFn: () => api.users.signature(userId) });
  const [problem, setProblem] = useState<string | null>(null);
  const stored = (saved: Profile) => {
    client.setQueryData(key, saved);
    void client.invalidateQueries({ queryKey: ['users'] });
    setProblem(null);
  };
  const failed = (error: unknown) => setProblem(describe(error).message);
  const upload = useMutation({
    mutationFn: async (file: File) =>
      api.users.setSignature(userId, file.type, await base64Of(file)),
    onSuccess: stored,
    onError: failed,
  });
  const remove = useMutation({
    mutationFn: () => api.users.removeSignature(userId),
    onSuccess: stored,
    onError: failed,
  });
  return (
    <Dialog
      title={`Signature for ${name}`}
      size="sm"
      onClose={onClose}
      footer={<Button onClick={onClose}>Done</Button>}
    >
      {current.data ? (
        <div className="stack gap-4">
          {problem ? <Alert tone="error">{problem}</Alert> : null}
          <SignatureEditor
            signature={current.data.signature ?? null}
            uploading={upload.isPending}
            removing={remove.isPending}
            onChoose={(file) => upload.mutate(file)}
            onRemove={() => remove.mutate()}
            onProblem={setProblem}
          />
        </div>
      ) : (
        <Skeleton rows={2} />
      )}
    </Dialog>
  );
}
