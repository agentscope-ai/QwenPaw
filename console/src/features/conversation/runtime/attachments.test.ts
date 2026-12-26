import { describe, expect, it, vi } from "vitest";
import * as apiConfig from "../../../api/config";
import { createConversationAttachments } from "./attachments";
import { createActivityGate } from "../../conversation-host/activityGate";
import type { ChatUploadResponse } from "../../../api/modules/chat";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

describe("conversation attachment ownership", () => {
  it.each(["local", "plugin"])(
    "releases admission when a subscriber closes the %s owner",
    (source) => {
      const scope = { agentId: "A", chatId: "one" };
      const gate = createActivityGate();
      const upload = vi.fn();
      const owner = createConversationAttachments({
        getScope: () => scope,
        gate,
        upload,
      });
      gate.subscribe(() => owner.dispose());
      const start = () =>
        source === "local"
          ? owner.add(new File(["a"], "a.txt"), null)
          : owner.importUploaded([{ response: { url: "a.txt" } }]);
      expect(start).toThrow("disposed");
      expect(upload).not.toHaveBeenCalled();
      expect(owner.getSnapshot()).toEqual([]);
      expect(gate.getOperations(scope)).toEqual([]);
    },
  );

  it.each(["remove", "retry"])(
    "handles a synchronous %s during retry admission",
    async (action) => {
      const scope = { agentId: "A", chatId: "one" };
      const gate = createActivityGate();
      const upload = vi
        .fn()
        .mockRejectedValueOnce(new Error("offline"))
        .mockResolvedValue({ url: "stored" });
      const owner = createConversationAttachments({
        getScope: () => scope,
        gate,
        upload,
      });
      const id = owner.add(new File(["a"], "a.txt"), null);
      await vi.waitFor(() =>
        expect(owner.getSnapshot()[0].retryable).toBe(true),
      );
      const unsubscribe = gate.subscribe(() => {
        unsubscribe();
        if (action === "remove") owner.remove(id);
        else owner.retry(id, null);
      });
      owner.retry(id, null);
      await vi.waitFor(() => expect(gate.getOperations(scope)).toEqual([]));
      expect(upload).toHaveBeenCalledTimes(action === "remove" ? 1 : 2);
      expect(owner.getSnapshot().map((file) => file.status)).toEqual(
        action === "remove" ? [] : ["ready"],
      );
      owner.dispose();
    },
  );

  it("atomically imports completed SDK files under the page gate and retains rejected attachments", () => {
    const scope = { agentId: "A", chatId: "chat" };
    const gate = createActivityGate();
    const upload = vi.fn();
    const owner = createConversationAttachments({
      getScope: () => scope,
      gate,
      upload,
    });
    const file = {
      name: "report.txt",
      status: "done",
      type: "text/plain",
      response: { url: "stored-report.txt" },
      url: "preview-only",
      size: 12,
      file_id: "server-id",
    };
    expect(() =>
      owner.importUploaded([file, { ...file, status: "uploading" }]),
    ).toThrow("not ready");
    expect(owner.getSnapshot()).toEqual([]);
    const permit = gate.tryFreeze(scope)!;
    expect(() => owner.importUploaded([file])).toThrow("switching");
    permit.release();
    const ids = owner.importUploaded([file]);
    file.response.url = "changed-later";
    expect(owner.capture(ids)).toEqual([
      {
        type: "file",
        file_url: "stored-report.txt",
        file_name: "report.txt",
        file_size: 12,
        file_id: "server-id",
      },
    ]);
    expect(upload).not.toHaveBeenCalled();
    owner.settle(ids, "rejected");
    expect(owner.getSnapshot()).toHaveLength(1);
    owner.settle(ids, "unknown");
    expect(owner.getSnapshot()).toEqual([]);
    owner.dispose();
    expect(() => owner.importUploaded([file])).toThrow("disposed");
  });
  it("converts host preview URLs before retry matching and serializing plugin media", () => {
    const base = "https://desktop.example.test/backend/api/files/preview/";
    const getApiUrl = vi
      .spyOn(apiConfig, "getApiUrl")
      .mockImplementation(
        (path) => "https://desktop.example.test/backend/api" + path,
      );
    const owner = createConversationAttachments({
      getScope: () => ({ agentId: "A", chatId: "chat" }),
    });
    const files = (token: string) => [
      {
        type: "image/png",
        response: { url: base + "media/%E5%9B%BE%20%231.png?token=" + token },
      },
      {
        type: "audio/wav",
        response: { url: base + "C%3A/media/one.wav?token=" + token },
      },
      {
        type: "video/mp4",
        response: {
          url: "/backend/api/files/preview/media/movie.mp4?token=" + token,
        },
      },
      {
        name: "note.txt",
        response: { url: base + "media/100%2525.txt?token=" + token + "#view" },
      },
    ];
    try {
      const ids = owner.importUploaded(files("synthetic-a"));
      expect(owner.capture(ids)).toEqual([
        { type: "image", image_url: "/media/图 #1.png" },
        {
          type: "audio",
          audio_url: "C:/media/one.wav",
          data: "C:/media/one.wav",
          format: "wav",
        },
        { type: "video", video_url: "/media/movie.mp4" },
        { type: "file", file_url: "/media/100%25.txt", file_name: "note.txt" },
      ]);
      expect(JSON.stringify(owner.getSnapshot())).not.toContain("synthetic-a");
      owner.settle(ids, "rejected");
      expect(owner.importUploaded(files("synthetic-b"))).toEqual(ids);
      expect(owner.getSnapshot()).toHaveLength(4);
      expect(() =>
        owner.importUploaded([
          ...files("synthetic-c"),
          { response: { url: base + "?token=empty" } },
        ]),
      ).toThrow();
      expect(owner.getSnapshot()).toHaveLength(4);
    } finally {
      owner.dispose();
      getApiUrl.mockRestore();
    }
  });
  it("preserves remote preview lookalikes, data URLs and literal local filenames", () => {
    const owner = createConversationAttachments({
      getScope: () => ({ agentId: "A", chatId: "chat" }),
    });
    const urls = [
      "https://external.example.test/api/files/preview/report.txt?version=1#part",
      "https://external.example.test/?redirect=/api/files/preview/test",
      "/workspace/files/preview/report?literal#name",
      "C:\\media\\test%23.txt",
      "data:image/png;base64,AA==",
    ];
    const ids = owner.importUploaded(
      urls.map((url) => ({ response: { url } })),
    );
    expect(owner.capture(ids).map((block) => block.file_url)).toEqual(urls);
    owner.dispose();
  });
  it("reuses retained plugin files one-to-one without matching unrelated uploads", async () => {
    const owner = createConversationAttachments({
      getScope: () => ({ agentId: "A", chatId: "chat" }),
      upload: vi.fn().mockResolvedValue({ url: "shared" }),
    });
    const local = owner.add(
      new File(["a"], "same.txt", { type: "text/plain" }),
      null,
    );
    await Promise.resolve();
    const file = {
      name: "same.txt",
      type: "text/plain",
      size: 1,
      response: { url: "shared" },
    };
    const ids = owner.importUploaded([file, file]);
    expect(new Set([local, ...ids]).size).toBe(3);
    owner.settle(ids, "rejected");
    const other = { ...file, response: { url: "different" } };
    expect(() => owner.importUploaded([file, {}])).toThrow();
    const retry = owner.importUploaded([structuredClone(file), other, file]);
    expect(retry).toEqual([ids[0], expect.any(String), ids[1]]);
    expect(owner.getSnapshot()).toHaveLength(4);
    owner.settle(retry, "accepted");
    expect(owner.getSnapshot().map((item) => item.id)).toEqual([local]);
    expect(owner.importUploaded([file])[0]).not.toBe(ids[0]);
    owner.dispose();
  });
  it("captures scope, holds the switch gate and ignores a canceled upload that completes late", async () => {
    const task = deferred<ChatUploadResponse>();
    const upload = vi.fn().mockReturnValue(task.promise);
    const gate = createActivityGate();
    let scope = { agentId: "A", chatId: "chat" };
    const owner = createConversationAttachments({
      getScope: () => scope,
      upload,
      gate,
    });
    const file = new File(["image"], "a.png", { type: "image/png" });
    const id = owner.add(file, null);
    expect(owner.getSnapshot()[0].localImage).toBe(file);
    expect(gate.tryFreeze(scope)).toBeNull();
    expect(() => owner.capture([id])).toThrow("not ready");
    scope = { agentId: "B", chatId: "other" };
    expect(upload).toHaveBeenCalledWith(file, {
      agentId: "A",
      signal: expect.any(AbortSignal),
    });
    owner.remove(id);
    expect(upload.mock.calls[0][1].signal.aborted).toBe(true);
    expect(gate.getOperations({ agentId: "A", chatId: "chat" })).toEqual([]);
    task.resolve({ url: "stored-a.png", file_name: "a.png" });
    await task.promise;
    expect(owner.getSnapshot()).toEqual([]);
    upload.mockClear();
    const unsubscribe = owner.subscribe(() => {
      const item = owner.getSnapshot()[0];
      if (item) owner.remove(item.id);
    });
    owner.add(file, null);
    expect(upload).not.toHaveBeenCalled();
    unsubscribe();
    owner.dispose();
  });

  it("consumes only submitted IDs, retains rejected uploads and encodes existing multimodal content", async () => {
    const upload = vi.fn(async (file: File) => ({
      url: `stored-${file.name}`,
      file_name: file.name,
    }));
    const owner = createConversationAttachments({
      getScope: () => ({ agentId: "A", chatId: "chat" }),
      upload,
      gate: createActivityGate(),
    });
    const image = owner.add(
      new File(["x"], "image.png", { type: "image/png" }),
      null,
    );
    const audio = owner.add(
      new File(["x"], "audio.wav", { type: "audio/wav" }),
      null,
    );
    const video = owner.add(
      new File(["x"], "video.mp4", { type: "video/mp4" }),
      null,
    );
    await vi.waitFor(() =>
      expect(owner.getSnapshot().every((item) => item.status === "ready")).toBe(
        true,
      ),
    );
    const captured = owner.capture([image, audio, video]);
    expect(captured).toEqual([
      { type: "image", image_url: "stored-image.png" },
      {
        type: "audio",
        data: "stored-audio.wav",
        audio_url: "stored-audio.wav",
        format: "wav",
      },
      { type: "video", video_url: "stored-video.mp4" },
    ]);
    const later = owner.add(new File(["你好"], "later.txt"), null);
    owner.settle([image], "rejected");
    expect(owner.getSnapshot().map((item) => item.id)).toContain(image);
    owner.settle([image, audio, video], "unknown");
    expect(owner.getSnapshot().map((item) => item.id)).toEqual([later]);
    await vi.waitFor(() =>
      expect(owner.capture([later])).toEqual([
        {
          type: "file",
          file_url: "stored-later.txt",
          file_name: "later.txt",
          file_size: 6,
        },
      ]),
    );
    expect(captured[0]).toEqual({
      type: "image",
      image_url: "stored-image.png",
    });
    owner.dispose();
  });

  it("does not revive a removed retry when the reduced size limit releases its lease", async () => {
    const gate = createActivityGate();
    const scope = { agentId: "A", chatId: "one" };
    const upload = vi.fn().mockRejectedValue(new Error("offline"));
    const owner = createConversationAttachments({
      getScope: () => scope,
      gate,
      upload,
    });
    const id = owner.add(new File(["x"], "a.txt"), null);
    await vi.waitFor(() => expect(owner.getSnapshot()[0].retryable).toBe(true));
    const unsubscribe = gate.subscribe(() => {
      if (!gate.getOperations(scope).length) owner.remove(id);
    });
    owner.retry(id, 0);
    unsubscribe();
    expect(owner.getSnapshot()).toEqual([]);
    expect(upload).toHaveBeenCalledOnce();
    owner.dispose();
  });

  it.each([{ url: "  " }, { url: 123 }, { url: "file", stored_name: {} }])(
    "blocks an invalid upload receipt and allows explicit retry %j",
    async (result) => {
      const scope = { agentId: "A", chatId: "one" };
      const gate = createActivityGate();
      const upload = vi
        .fn()
        .mockResolvedValueOnce(result)
        .mockResolvedValueOnce({ url: "a.txt", stored_name: "stored a.txt" });
      const owner = createConversationAttachments({
        getScope: () => scope,
        gate,
        upload,
      });
      const id = owner.add(new File(["a"], "a.txt"), null);
      await vi.waitFor(() => expect(gate.getOperations(scope)).toEqual([]));
      expect(owner.getSnapshot()[0]).toMatchObject({
        status: "error",
        retryable: true,
        invalidReceipt: true,
      });
      expect(() => owner.capture([id])).toThrow();
      owner.retry(id, null);
      await vi.waitFor(() => expect(gate.getOperations(scope)).toEqual([]));
      expect(owner.capture([id])[0].file_url).toBe("stored a.txt");
      owner.dispose();
    },
  );

  it("rejects oversized files before dispatch and aborts all pending uploads on disposal", async () => {
    const upload = vi.fn().mockReturnValue(new Promise(() => {}));
    const gate = createActivityGate();
    const scope = { agentId: "A", chatId: "" };
    const owner = createConversationAttachments({
      getScope: () => scope,
      upload,
      gate,
    });
    const maximum = 1024 * 1024;
    const oversized = owner.add(
      new File([new Uint8Array(maximum + 1)], "large.bin"),
      1,
    );
    expect(upload).not.toHaveBeenCalled();
    expect(owner.getSnapshot()[0]).toMatchObject({ status: "error" });
    expect(() => owner.capture([oversized])).toThrow();
    expect(gate.getOperations(scope)).toEqual([]);
    owner.add(new File([new Uint8Array(maximum)], "pending.bin"), 1);
    expect(upload).toHaveBeenCalledOnce();
    owner.dispose();
    expect(upload.mock.calls[0][1].signal.aborted).toBe(true);
    expect(gate.getOperations(scope)).toEqual([]);
    expect(owner.getSnapshot()).toEqual([]);
  });

  it.each([
    ['Upload failed: 503 - {"detail":"稍后重试"}', "稍后重试"],
    [
      'Upload failed: 422 - {"detail":[{"loc":["body","file"],"msg":"invalid"}]}',
      "file: invalid",
    ],
    ["offline", "offline"],
  ])(
    "shows the upload failure without the response envelope: %s",
    async (message, expected) => {
      const owner = createConversationAttachments({
        getScope: () => ({ agentId: "A", chatId: "chat" }),
        upload: vi.fn().mockRejectedValue(new Error(message)),
        gate: createActivityGate(),
      });
      try {
        owner.add(new File(["x"], "a.txt"), null);
        await vi.waitFor(() =>
          expect(owner.getSnapshot()[0].retryable).toBe(true),
        );
        expect(owner.getSnapshot()[0].error).toBe(expected);
      } finally {
        owner.dispose();
      }
    },
  );

  it("retries only in the original scope and drops late retry results after removal", async () => {
    const scope = { agentId: "A", chatId: "one" };
    const gate = createActivityGate();
    const late = deferred<ChatUploadResponse>();
    const upload = vi
      .fn()
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValue(late.promise);
    const owner = createConversationAttachments({
      getScope: () => scope,
      gate,
      upload,
    });
    const file = new File(["x"], "a.txt");
    const id = owner.add(file, null);
    await vi.waitFor(() => expect(owner.getSnapshot()[0].retryable).toBe(true));
    scope.chatId = "two";
    owner.retry(id, null);
    expect(upload).toHaveBeenCalledOnce();
    scope.chatId = "one";
    const permit = gate.tryFreeze(scope)!;
    expect(() => owner.retry(id, null)).toThrow("switching");
    permit.release();
    owner.retry(id, null);
    owner.retry(id, null);
    expect(upload).toHaveBeenCalledTimes(2);
    expect(upload.mock.calls[1][0]).toBe(file);
    expect(gate.getOperations(scope)).toEqual(["upload"]);
    owner.remove(id);
    expect(upload.mock.calls[1][1].signal.aborted).toBe(true);
    late.resolve({ url: "a", file_name: "a.txt" });
    await late.promise;
    owner.retry(id, null);
    expect(upload).toHaveBeenCalledTimes(2);
    expect(owner.getSnapshot()).toEqual([]);
    expect(gate.getOperations(scope)).toEqual([]);
    owner.dispose();
  });
  it("rechecks size on retry and forgets failed files on disposal", async () => {
    const upload = vi.fn().mockRejectedValue(new Error("offline"));
    const owner = createConversationAttachments({
      getScope: () => ({ agentId: "A", chatId: "one" }),
      gate: createActivityGate(),
      upload,
    });
    const file = new File(["x"], "a.txt");
    const id = owner.add(file, null);
    const other = owner.add(file, null);
    await vi.waitFor(() =>
      expect(owner.getSnapshot().every((item) => item.retryable)).toBe(true),
    );
    owner.retry(id, 0);
    expect(owner.getSnapshot()[0]).toMatchObject({
      id,
      status: "error",
      sizeLimitMb: 0,
    });
    owner.retry(id, null);
    owner.dispose();
    owner.retry(other, null);
    expect(upload).toHaveBeenCalledTimes(2);
  });
});

it("keeps local and plugin attachments independent without randomUUID", () => {
  const owner = createConversationAttachments({
    getScope: () => ({ agentId: "A", chatId: "one" }),
    gate: createActivityGate(),
    upload: vi.fn().mockResolvedValue({ url: "stored", file_name: "one" }),
  });
  vi.stubGlobal("crypto", {
    getRandomValues: crypto.getRandomValues.bind(crypto),
  });
  try {
    const local = owner.add(new File(["x"], "one.txt"), null);
    const [plugin] = owner.importUploaded([
      { name: "report.txt", response: { url: "stored-report.txt" } },
    ]);
    expect(local).not.toEqual(plugin);
    owner.remove(local);
    expect(owner.getSnapshot().map((item) => item.id)).toEqual([plugin]);
  } finally {
    vi.unstubAllGlobals();
    owner.dispose();
  }
});
