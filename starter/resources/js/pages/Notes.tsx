import type { FormEvent } from "react";
import { Head, Link, useForm, usePage } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";

type NoteItem = {
  id: number;
  title: string;
  body: string | null;
  created_at?: string | null;
};

type NotesProps = {
  notes: NoteItem[];
};

export default function Notes({ notes }: NotesProps) {
  const { _, ngettext } = useI18n();
  const { flash } = usePage();
  const flashStatus = typeof flash.status === "string" ? flash.status : null;
  const form = useForm({ title: "", body: "" });
  const titleError = form.errors.title?.[0];
  const bodyError = form.errors.body?.[0];

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    form.post("/notes", {
      preserveScroll: true,
      onSuccess: () => form.reset(),
    });
  }

  return (
    <>
      <Head title={`${_("Notes")} — Karu`} />
      <main className="mx-auto min-h-dvh max-w-3xl px-4 py-8 sm:px-6 sm:py-12">
        <div className="mb-6 flex flex-wrap items-center justify-between gap-3 sm:mb-8">
          <div>
            <Link
              href="/"
              className="inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent hover:opacity-80"
            >
              <span aria-hidden="true" className="inline-block rtl:rotate-180">←</span>{" "}
              {_("Back to Welcome")}
            </Link>
            <h1 className="mt-1 text-2xl font-semibold tracking-tight text-ink sm:text-3xl">
              {_("Notes")}
            </h1>
          </div>
          <span className="rounded-full border border-border bg-surface px-3 py-1 text-xs font-medium text-ink-muted">
            {ngettext("{n} note", "{n} notes", notes.length)}
          </span>
        </div>

        {flashStatus ? (
          <p role="status">{flashStatus}</p>
        ) : null}

        <section className="rounded-xl border border-border bg-surface p-5 shadow-sm sm:p-6">
          <h2 className="text-base font-semibold text-ink">{_("Create a note")}</h2>
          <form onSubmit={handleSubmit}>
            <div>
              <label htmlFor="note-title">
                {_("Title")}
              </label>
              <input
                id="note-title"
                name="title"
                aria-invalid={titleError ? true : undefined}
                aria-describedby={titleError ? "note-title-error" : undefined}
                dir="auto"
                type="text"
                value={form.data.title}
                onChange={(e) => form.setData("title", e.target.value)}
                placeholder={_("Ship Karu Inertia v3 starter")}
              />
              {titleError ? (
                <p id="note-title-error" role="alert">
                  {titleError}
                </p>
              ) : null}
            </div>

            <div>
              <label htmlFor="note-body">
                {_("Body")}
              </label>
              <textarea
                id="note-body"
                name="body"
                aria-invalid={bodyError ? true : undefined}
                aria-describedby={bodyError ? "note-body-error" : undefined}
                dir="auto"
                rows={3}
                value={form.data.body}
                onChange={(e) => form.setData("body", e.target.value)}
                placeholder={_("Optional details...")}
              />
              {bodyError ? (
                <p id="note-body-error" role="alert">
                  {bodyError}
                </p>
              ) : null}
            </div>

            <button type="submit" disabled={form.processing}>
              {form.processing ? _("Saving...") : _("Save note")}
            </button>
          </form>
        </section>

        <section className="mt-8 space-y-3">
          {notes.length === 0 ? (
            <div className="rounded-xl border border-dashed border-border p-8 text-center text-sm text-ink-muted">
              {_("No notes yet. Create your first note above.")}
            </div>
          ) : (
            notes.map((note) => (
              <article
                key={note.id}
                className="rounded-xl border border-border bg-surface p-5"
              >
                <div className="flex items-start justify-between gap-4">
                  <h3 dir="auto" className="text-base font-semibold text-ink">
                    {note.title}
                  </h3>
                  <span className="shrink-0 text-xs text-ink-muted">
                    #{note.id}
                  </span>
                </div>
                {note.body ? (
                  <p dir="auto" className="mt-2 whitespace-pre-wrap text-sm leading-relaxed text-ink-muted">
                    {note.body}
                  </p>
                ) : null}
              </article>
            ))
          )}
        </section>
      </main>
    </>
  );
}
