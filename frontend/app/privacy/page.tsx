import Link from "next/link";

export const metadata = {
  title: "Privacy and your data · DocLens",
};

// Plain-language summary of how DocLens handles documents. Keep in step with
// DOCLENS_RETENTION_DAYS / DOCLENS_RETENTION_WARNING_DAYS on the backend.
const RETENTION_DAYS = 30;
const WARNING_DAYS = 7;

export default function PrivacyPage() {
  return (
    <main className="min-h-screen bg-[#f6f5f1] px-6 py-12 text-[#1b2b36]">
      <article className="mx-auto max-w-2xl space-y-8 leading-7">
        <header className="space-y-2">
          <p className="text-sm">
            <Link href="/dashboard" className="underline underline-offset-4">Back to DocLens</Link>
          </p>
          <h1 className="text-3xl font-semibold">Privacy and your data</h1>
          <p>This page explains, in plain words, what happens to the documents you upload.</p>
        </header>

        <section className="space-y-2">
          <h2 className="text-xl font-semibold">Only you can see your documents</h2>
          <p>
            Every document you upload is linked to your account. Searches and answers only ever
            use your own documents. Other users cannot see, search or delete them.
          </p>
        </section>

        <section className="space-y-2">
          <h2 className="text-xl font-semibold">Signing in</h2>
          <p>
            You can sign in with Google, LinkedIn or an email address and password. Sign-in is
            handled by our account service, which keeps your name, email address and login
            details. DocLens itself only receives your account ID and your verified email address.
            We use the email address only for notices about your data, such as the automatic
            clean-up warning below.
          </p>
        </section>

        <section className="space-y-2">
          <h2 className="text-xl font-semibold">Where your documents are kept</h2>
          <p>Each document is kept in three places on the DocLens server:</p>
          <ul className="list-disc space-y-1 pl-6">
            <li>the original PDF file, in file storage;</li>
            <li>the text passages used to search it, in the search index;</li>
            <li>its name, size and status, in the database.</li>
          </ul>
          <p>
            When you ask a question, your question and the most relevant passages are sent to
            the AI service that writes the answer (currently Google Gemini).
          </p>
        </section>

        <section className="space-y-2">
          <h2 className="text-xl font-semibold">Signing out keeps your documents</h2>
          <p>Signing out does not delete anything. Your documents are there when you sign back in.</p>
        </section>

        <section className="space-y-2">
          <h2 className="text-xl font-semibold">Deleting a document</h2>
          <p>
            Choose <strong>Delete</strong> next to a document. It is removed from file storage, the
            search index and the database at the same time. This cannot be undone.
          </p>
        </section>

        <section className="space-y-2">
          <h2 className="text-xl font-semibold">Deleting your account</h2>
          <p>
            Choose <strong>Delete my account and data</strong> at the bottom of the document list.
            Every document, file, search passage and record belonging to you is removed, your
            sign-in account is deleted, and you are signed out. This cannot be undone.
          </p>
        </section>

        <section className="space-y-2">
          <h2 className="text-xl font-semibold">Automatic clean-up after {RETENTION_DAYS} days</h2>
          <p>
            To keep storage tidy, a document that has not been used for {RETENTION_DAYS} days is
            deleted automatically, in the same way as above. Asking a question about a document,
            or uploading it again, counts as using it and restarts the {RETENTION_DAYS} days.
          </p>
          <p>
            We email you {WARNING_DAYS} days before a document is deleted, and the document list
            always shows the date each document will be deleted if it stays unused.
          </p>
        </section>
      </article>
    </main>
  );
}
