/**
 * A module's view, held in the address as ?tab= rather than in component state.
 *
 * Work hands off between modules, so a view has to be addressable for one screen to
 * send the operator to the right view of another. It also makes a view bookmarkable
 * and the browser's back button meaningful.
 */

import { useCallback } from "react";
import { useSearchParams } from "react-router-dom";

/**
 * The address's parameters as they stand now.
 *
 * React Router hands a functional update the parameters this render saw, so two changes
 * made one after the other (clearing ``new`` and then ``supplier``, say) each start from
 * the old address and the second undoes the first. Reading the live address instead
 * lets any number of changes stack.
 */
export function liveParameters(): URLSearchParams {
  return new URLSearchParams(window.location.search);
}

/**
 * The named view, and a function that moves to another.
 *
 * An unrecognised name falls back, so a stale link still opens the module. Moving to
 * the fallback clears the parameter.
 */
export function useView<T extends string>(
  allowed: readonly T[],
  fallback: T,
): [T, (next: T) => void] {
  const [parameters, setParameters] = useSearchParams();
  const asked = parameters.get("tab");
  const view = allowed.includes(asked as T) ? (asked as T) : fallback;

  const move = useCallback(
    (next: T) => {
      setParameters(
        () => {
          const changed = liveParameters();
          if (next === fallback) changed.delete("tab");
          else changed.set("tab", next);
          return changed;
        },
        { replace: true },
      );
    },
    [fallback, setParameters],
  );

  return [view, move];
}

/**
 * A one-off instruction in the address: one screen asking another to open a form or
 * dialog. The caller clears it once acted upon, so a refresh does not repeat it.
 */
export function useInstruction(name: string): [string | null, () => void] {
  const [parameters, setParameters] = useSearchParams();
  const value = parameters.get(name);

  const clear = useCallback(() => {
    setParameters(
      () => {
        const changed = liveParameters();
        changed.delete(name);
        return changed;
      },
      { replace: true },
    );
  }, [name, setParameters]);

  return [value, clear];
}
