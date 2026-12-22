// A modal confirmation step (mock-ups 07-delete-profile-confirm, 07-delete-org-data-confirm): focus
// moves to the title when it opens, Tab and Shift+Tab stay inside it, and Escape or Cancel close it and
// give the focus back to the element that opened it. Styles: `.scrim` and `.dialog` in base.css.
import {
  type KeyboardEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

export type DialogClose = {
  /** Closes the dialog and gives the focus back to the element that opened it. */
  cancel: () => void;
};

export function ConfirmDialog({
  title,
  onCancel,
  busy = false,
  children,
}: {
  title: string;
  /** Called on Escape or Cancel; the dialog then gives the focus back to its opener. */
  onCancel: () => void;
  /** While the confirmed action runs, Escape does not close the dialog (its answer is awaited). */
  busy?: boolean;
  children: (close: DialogClose) => ReactNode;
}) {
  const titleId = useId();
  const box = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  // The element that opened the dialog, read once when it opens.
  const [opener] = useState<Element | null>(() => document.activeElement);

  useEffect(() => {
    heading.current?.focus();
  }, []);

  const cancel = useCallback(() => {
    onCancel();
    if (opener instanceof HTMLElement && opener.isConnected && opener !== document.body) {
      opener.focus();
    }
  }, [onCancel, opener]);

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      // The supplier card closes on Escape too: the dialog takes this one.
      event.preventDefault();
      event.stopPropagation();
      if (!busy) cancel();
      return;
    }
    if (event.key !== "Tab" || !box.current) return;
    const items = [...box.current.querySelectorAll<HTMLElement>(FOCUSABLE)];
    const first = items[0];
    const last = items[items.length - 1];
    if (!first || !last) return;
    const active = document.activeElement;
    if (event.shiftKey && (active === first || active === heading.current)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  };

  // Rendered at the end of the page body, so that the screen around it (the supplier card's own theme
  // included) does not restyle it. React still passes its key events up to the opener's screen.
  return createPortal(
    <div className="scrim">
      <div
        className="dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        ref={box}
        onKeyDown={onKeyDown}
      >
        <h2 id={titleId} ref={heading} tabIndex={-1}>
          {title}
        </h2>
        {children({ cancel })}
      </div>
    </div>,
    document.body,
  );
}
