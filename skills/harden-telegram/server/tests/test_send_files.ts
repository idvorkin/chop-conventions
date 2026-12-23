#!/usr/bin/env bun
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "fs";
/**
 * Unit tests for server.ts's sendFiles: a file Telegram refuses must not make
 * the caller send the text again. Extracts the shipped block, like
 * test_channel_gate.ts.
 *
 * Run:  bun skills/harden-telegram/server/tests/test_send_files.ts
 * Exit: 0 on pass, 1 on failure.
 */
import assert from "node:assert/strict";
import { tmpdir } from "os";
import { dirname, join } from "path";

const source = readFileSync(
	join(dirname(import.meta.dir), "server.ts"),
	"utf8",
);
const start = source.indexOf("// --- BEGIN send-files logic");
const end = source.indexOf("// --- END send-files logic ---");
const photoExts = source.match(/^const PHOTO_EXTS = .*$/m);
assert(
	start >= 0 && end > start && photoExts,
	"send-files markers missing from server.ts",
);

const scratch = mkdtempSync(join(tmpdir(), "send-files-"));
const modulePath = join(scratch, "send.ts");
writeFileSync(
	modulePath,
	`import { extname } from 'path'\n${photoExts[0]}\n${source.slice(start, end)}`,
);
const { sendFiles } = await import(modulePath);
rmSync(scratch, { recursive: true });

const refuse = (error_code: number) => async () => {
	throw Object.assign(new Error(`refused ${error_code}`), { error_code });
};

// A photo Telegram refuses goes out as a document.
{
	const ids = [1];
	await sendFiles(["/a.png"], ids, {
		photo: refuse(400),
		document: async () => ({ message_id: 2 }),
	});
	assert.deepEqual(ids, [1, 2]);
}

// A failure that may have gone through is not retried, and names what was sent.
{
	const documents: string[] = [];
	const send = {
		photo: refuse(500),
		document: async (f: string) => {
			documents.push(f);
			return { message_id: 9 };
		},
	};
	await assert.rejects(
		sendFiles(["/doc.pdf", "/a.png"], [1], send),
		/already sent \(ids: 1, 9\); do not send it again\. File \/a\.png failed: refused 500/,
	);
	assert.deepEqual(documents, ["/doc.pdf"]);
}

console.log("ok");
