import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import type { PaperlessMetadataView } from "@/api/client";
import { CSRF_HEADER } from "@/api/csrf";
import type { Note, TaskDetail } from "@/api/tasks";
import { applyFormat } from "@/components/TaskNotes";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const HOME = "0190a000-0000-7000-8000-0000000000c1";
const URL = `/api/v1/tasks/${HOME}/1`;

const METADATA: PaperlessMetadataView = {
  status: { refreshed_at: "2026-12-02T09:00:00Z", error: null, refreshing: false, counts: {} },
  correspondents: [],
  document_types: [],
  tags: [],
  custom_fields: [],
  task_field: null,
} as unknown as PaperlessMetadataView;

const TASK: TaskDetail = {
  instance_id: HOME,
  instance_name: "Heim",
  paperless_id: 1,
  paperless_url: "http://paperless/documents/1/details",
  modified: "2026-12-01T10:00:00Z",
  title: "Brief",
  created: null,
  correspondent: null,
  document_type: null,
  tags: [],
  archive_serial_number: null,
  added: null,
  custom_fields: [],
  locked_fields: [],
  task_field: null,
  due_field: null,
  is_invoice: false,
  is_open: false,
  preview: "link",
};

function note(id: number, overrides: Partial<Note> = {}): Note {
  return {
    id,
    text: `Notiz ${String(id)}`,
    markdown: true,
    created: "2026-12-01T08:00:00Z",
    author: "alice",
    own: true,
    ...overrides,
  };
}

type Handlers = Parameters<typeof mockApi>[0];

function api(notes: () => Note[] | Response, extra: Handlers = {}) {
  return mockApi({
    "GET /api/v1/auth/me": () => json(ALICE),
    "GET /api/v1/meta": () => json(META),
    [`GET /api/v1/paperless/instances/${HOME}/metadata`]: () => json(METADATA),
    [`GET ${URL}`]: () => json(TASK),
    [`GET ${URL}/history`]: () =>
      json({ status: null, flagged_at: null, done_at: null, events: [] }),
    [`GET ${URL}/notes`]: () => {
      const value = notes();
      return value instanceof Response ? value : json({ notes: value });
    },
    ...extra,
  });
}

beforeEach(() => {
  document.cookie = "digarta_csrf=csrf-123; path=/";
});

describe("applyFormat", () => {
  it("wraps the selection or puts the cursor between the markers", () => {
    expect(applyFormat("ab cd", 3, 5, "bold")).toEqual({ text: "ab **cd**", start: 5, end: 7 });
    expect(applyFormat("ab", 2, 2, "italic")).toEqual({ text: "ab__", start: 3, end: 3 });
    expect(applyFormat("x", 0, 1, "link")).toEqual({ text: "[x](https://)", start: 1, end: 2 });
    expect(applyFormat("a\nb", 0, 3, "code").text).toBe("```\na\nb\n```");
    expect(applyFormat("a", 0, 1, "code").text).toBe("`a`");
  });

  it("prefixes every selected line", () => {
    expect(applyFormat("eins\nzwei", 2, 7, "list").text).toBe("- eins\n- zwei");
    expect(applyFormat("eins\nzwei", 0, 9, "ordered").text).toBe("1. eins\n2. zwei");
    expect(applyFormat("x\ny", 2, 3, "task").text).toBe("x\n- [ ] y");
    expect(applyFormat("Titel", 0, 0, "heading").text).toBe("## Titel");
    expect(applyFormat("z", 1, 1, "quote").text).toBe("> z");
  });
});

describe("task notes", () => {
  it("shows all notes; only own ones can be deleted", async () => {
    api(() => [
      note(11, { text: "**wichtig**" }),
      note(10, { author: "bob", own: false, markdown: false, text: "Zeile 1\n**kein** Markdown" }),
    ]);
    await renderApp(`/tasks/${HOME}/1`);
    const items = await screen.findAllByRole("listitem");
    const [own, foreign] = items as [HTMLElement, HTMLElement];
    expect(screen.getByRole("heading", { name: "Notes (2)" })).toBeInTheDocument();
    expect(within(own).getByText("wichtig").tagName).toBe("STRONG");
    expect(within(own).getByText(/alice \(you\)/)).toBeInTheDocument();
    expect(within(own).getByRole("button", { name: "Delete note 11" })).toBeInTheDocument();
    expect(within(foreign).queryByRole("button")).toBeNull();
    // A plain-text note is shown as it was written.
    expect(within(foreign).getByText(/\*\*kein\*\* Markdown/)).toHaveClass("whitespace-pre-wrap");
  });

  it("writes a note with toolbar and preview and adds it", async () => {
    const notes: Note[] = [];
    const requests = api(() => notes, {
      [`POST ${URL}/notes`]: async (request: Request) => {
        const body = (await request.json()) as { text: string };
        notes.unshift(note(20, { text: body.text }));
        return json({ notes }, 201);
      },
    });
    await renderApp(`/tasks/${HOME}/1`);
    const user = userEvent.setup();
    expect(await screen.findByText("No notes yet.")).toBeInTheDocument();
    const add = screen.getByRole("button", { name: "Add note" });
    expect(add).toBeDisabled();
    await user.type(screen.getByRole("textbox", { name: "New note" }), "Anrufen");
    await user.click(screen.getByRole("button", { name: "Bold" }));
    await user.keyboard("heute"); // the cursor is between the markers
    expect(screen.getByRole("textbox", { name: "New note" })).toHaveValue("Anrufen**heute**");
    expect(screen.getByText("16 / 10000 characters")).toBeInTheDocument();

    await user.clear(screen.getByRole("textbox", { name: "New note" }));
    await user.type(screen.getByRole("textbox", { name: "New note" }), "Bitte **heute**");
    await user.click(screen.getByRole("tab", { name: "Preview" }));
    expect(within(screen.getByTestId("note-preview")).getByText("heute").tagName).toBe("STRONG");
    await user.click(screen.getByRole("button", { name: "Add note" }));

    expect(await screen.findByText("Note saved.")).toBeInTheDocument();
    const post = requests.find((r) => r.method === "POST");
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(await post?.json()).toEqual({ text: "Bitte **heute**" });
    expect(screen.getByRole("textbox", { name: "New note" })).toHaveValue("");
    expect(screen.getByRole("heading", { name: "Notes (1)" })).toBeInTheDocument();
  });

  it("deletes an own note only after a confirmation", async () => {
    let notes = [note(11), note(12)];
    const requests = api(() => notes, {
      [`DELETE ${URL}/notes/11`]: () => {
        notes = notes.filter((n) => n.id !== 11);
        return json({ notes });
      },
      [`DELETE ${URL}/notes/12`]: () => json({ detail: "not_own" }, 403),
    });
    await renderApp(`/tasks/${HOME}/1`);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Delete note 11" }));
    const dialog = screen.getByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(requests.filter((r) => r.method === "DELETE")).toHaveLength(0);

    await user.click(screen.getByRole("button", { name: "Delete note 11" }));
    await user.click(screen.getByRole("button", { name: "Delete for good" }));
    expect(await screen.findByText("Note deleted.")).toBeInTheDocument();
    expect(screen.queryByText("Notiz 11")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Delete note 12" }));
    await user.click(screen.getByRole("button", { name: "Delete for good" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "You can only delete your own notes.",
    );
    expect(screen.getByText("Notiz 12")).toBeInTheDocument();
  });

  it("explains a failed load and a refused note", async () => {
    api(() => json({ detail: "permission_denied" }, 409), {
      [`POST ${URL}/notes`]: () => json({ detail: "permission_denied" }, 409),
    });
    await renderApp(`/tasks/${HOME}/1`);
    expect(await screen.findByText(/may not change notes of this document/)).toBeInTheDocument();
    const user = userEvent.setup();
    await user.type(screen.getByRole("textbox", { name: "New note" }), "x");
    await user.click(screen.getByRole("button", { name: "Add note" }));
    expect(await screen.findAllByText(/may not change notes of this document/)).toHaveLength(2);
    expect(screen.getByRole("textbox", { name: "New note" })).toHaveValue("x"); // kept
  });

  it("warns before leaving with an unsaved note", async () => {
    api(() => []);
    const { router } = await renderApp(`/tasks/${HOME}/1`);
    const user = userEvent.setup();
    await user.type(await screen.findByRole("textbox", { name: "New note" }), "Entwurf");
    await user.click(screen.getByRole("link", { name: "Back to tasks" }));
    expect(await screen.findByText(/You have unsaved changes/)).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(`/tasks/${HOME}/1`);
  });
});
