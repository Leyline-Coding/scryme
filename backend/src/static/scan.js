// Web card scanner page (/scan).
//
// Recognition runs in CollectorVision's scanner worker (vendored, AGPL-3.0, under
// static/vendor/collectorvision and served from /scan/rt). This file is scryme's own: it owns the
// camera, decides when a match is good enough to count, keeps the tray, and commits it.
//
// The worker is driven through its message protocol rather than through upstream's applet, because
// the applet owns the camera and scryme also needs a photo mode: a phone reaching scryme over
// plain http on a LAN is not a "secure context", so the browser will not give it a camera stream,
// but it can still take a photo through a file input.
(function () {
  "use strict";

  const config = JSON.parse(document.getElementById("scan-config").textContent);
  const RUNTIME = new URL(config.runtime_url + "/", window.location.href);
  const STORAGE_KEY = "scryme.scan.v1";

  // A match counts once the same card has topped MATCH_STREAK frames in a row at or above the
  // score threshold. These are upstream's defaults for its own scanner.
  const MATCH_THRESHOLD = 0.5;
  const MATCH_STREAK = 2;
  // After a card is added, the same card is ignored until the frame has been empty for this many
  // frames (or a different card is shown). Upstream's scanner re-arms on a timer instead; here a
  // card left under the camera must not keep adding itself, because a copy counted twice is a
  // quietly wrong collection while a copy not counted is one tap on the quantity box.
  const EMPTY_FRAMES_TO_REARM = 2;
  const FRAME_INTERVAL_MS = 150;
  const MIN_CORNER_CONFIDENCE = 0.02;
  const LOOKUP_BATCH = 20;

  const STAGE_LABELS = {
    detector: "Loading the card detector",
    embedder: "Loading the card recogniser",
    catalog: "Loading the card catalog",
    warmup: "Warming up",
  };

  // Which way a camera faces, when the browser's label is one of Android's internal names
  // ("Facing front:3", "camera2 1, facing back"), which mean little in a menu. Labels that are
  // already written for people (iOS's "Back Ultra Wide Camera", a webcam's model name) do not
  // match and are left alone.
  function cameraFacing(label) {
    const match = /\bfacing[\s:]*(front|user|back|rear|environment)\b/i.exec(label);
    if (!match) return "";
    return /front|user/i.test(match[1]) ? "Front" : "Back";
  }

  // The camera menu: "Front Camera" / "Back Camera", numbered from 1 in the order the browser
  // lists them when a side has several lenses. Any other label is kept, minus the USB id some
  // browsers append.
  function cameraChoices(devices) {
    const facings = devices.map((device) => cameraFacing(device.label || ""));
    const totals = {};
    facings.forEach((facing) => { totals[facing] = (totals[facing] || 0) + 1; });
    const seen = {};
    return devices.map((device, index) => {
      const facing = facings[index];
      let label;
      if (facing) {
        seen[facing] = (seen[facing] || 0) + 1;
        label = facing + " Camera" + (totals[facing] > 1 ? " " + seen[facing] : "");
      } else {
        label = (device.label || "").trim().replace(/\([0-9a-f]{4}:[0-9a-f]{4}\)$/i, "").trim()
          || "Camera " + (index + 1);
      }
      return { id: device.deviceId, label };
    });
  }

  function randomId() {
    // crypto.randomUUID needs a secure context; getRandomValues does not, and photo mode exists
    // precisely for pages that are not one.
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    const bytes = new Uint8Array(16);
    window.crypto.getRandomValues(bytes);
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  function loadSaved() {
    try {
      const saved = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "{}");
      return saved && typeof saved === "object" ? saved : {};
    } catch {
      // Storage is blocked or holds something unreadable: start with an empty tray.
      return {};
    }
  }

  function scanPage() {
    const saved = loadSaved();
    return {
      readOnly: config.read_only,
      maxRows: config.max_rows,
      assets: config.assets,

      // setup | downloading | loading | ready | error
      phase: "setup",
      loadMessage: "",
      loadRatio: 0,
      errorMessage: "",

      canLive: Boolean(
        window.isSecureContext && navigator.mediaDevices?.getUserMedia,
      ),
      mode: "photo",
      cameras: [],
      cameraId: saved.cameraId || "",
      cameraOn: false,
      torchAvailable: false,
      torchOn: false,
      // Focus modes the open camera lets a page set (empty when the browser exposes none), and
      // where the last tap landed, as fractions of the picture, for the ring drawn over it.
      focusModes: [],
      focusRing: { x: 0.5, y: 0.5, show: false },
      status: "",
      lastMatch: null,
      sound: saved.sound !== false,

      location: saved.location || "",
      finish: saved.finish || "normal",
      condition: saved.condition || "",
      language: saved.language || "en",

      // Saved rows carry only what identifies them; the card details are looked up again.
      tray: (Array.isArray(saved.tray) ? saved.tray : [])
        .filter((row) => row && typeof row.id === "string")
        .map((row) => ({
          key: String(row.key || randomId()),
          id: row.id,
          quantity: Math.max(1, Math.floor(Number(row.quantity) || 1)),
          finish: ["normal", "foil", "etched"].includes(row.finish) ? row.finish : "normal",
          card: null,
          unknown: false,
        })),
      trayKey: saved.trayKey || "",
      committing: false,
      commitError: "",
      committed: null,

      picker: { open: false, rowKey: "", loading: false, printings: [], error: "" },

      // Not reactive state: handles and per-frame bookkeeping.
      _worker: null,
      _stream: null,
      _busy: false,
      _timer: null,
      _streak: [],
      _lastKey: "",
      _emptyFrames: 0,
      _pendingPhoto: false,
      _pollTimer: null,
      _audio: null,

      init() {
        this.mode = this.canLive ? "live" : "photo";
        this.$watch("location", () => this.save());
        this.$watch("finish", () => this.save());
        this.$watch("condition", () => this.save());
        this.$watch("language", () => this.save());
        this.$watch("sound", () => this.save());
        window.addEventListener("pagehide", () => this.stopCamera());
        document.addEventListener("visibilitychange", () => {
          if (document.hidden) this.stopCamera();
        });
        void this.describe(this.tray.map((row) => row.id));
        if (this.assets.progress.state === "running") {
          this.phase = "downloading";
          this.pollAssets();
        } else if (this.assets.ready) {
          void this.startWorker();
        }
      },

      // --- first-run download ----------------------------------------------------------------

      async downloadAssets() {
        this.errorMessage = "";
        this.phase = "downloading";
        try {
          const response = await fetch("/scan/assets/sync", { method: "POST" });
          if (!response.ok) throw new Error(await this.detail(response));
          this.assets = await response.json();
          this.pollAssets();
        } catch (error) {
          this.fail(error);
        }
      },

      pollAssets() {
        window.clearTimeout(this._pollTimer);
        this._pollTimer = window.setTimeout(async () => {
          try {
            const response = await fetch("/scan/assets/status");
            if (!response.ok) throw new Error(await this.detail(response));
            this.assets = await response.json();
          } catch (error) {
            this.fail(error);
            return;
          }
          const progress = this.assets.progress;
          if (progress.state === "running") {
            this.pollAssets();
          } else if (progress.state === "error") {
            this.fail(new Error(progress.message || "The download failed."));
          } else if (this.assets.ready) {
            void this.startWorker();
          } else {
            this.phase = "setup";
          }
        }, 1000);
      },

      get downloadPercent() {
        const progress = this.assets.progress;
        if (!progress.total) return 0;
        return Math.min(100, Math.round((progress.done / progress.total) * 100));
      },

      // --- worker ------------------------------------------------------------------------------

      async startWorker() {
        this.phase = "loading";
        this.loadMessage = "Starting the scanner";
        this.loadRatio = 0;
        try {
          const manifestUrl = new URL("assets/manifest.json", RUNTIME);
          const response = await fetch(manifestUrl, { cache: "no-store" });
          if (!response.ok) throw new Error("The scanner's model list could not be loaded.");
          const manifest = await response.json();

          const workerUrl = new URL("scanner.worker.mjs", RUNTIME);
          workerUrl.searchParams.set("v", manifest.version || "1");
          this._worker = new Worker(workerUrl, { type: "module" });
          this._worker.addEventListener("message", (event) => this.onWorkerMessage(event.data));
          this._worker.addEventListener("error", (event) => {
            this.fail(new Error(event.message || "The scanner could not start in this browser."));
          });
          this._worker.postMessage({
            type: "init",
            manifest,
            assetBasePath: new URL("assets", RUNTIME).href,
            catalogMode: "v2",
            catalogFeedUrl: new URL("catalog/catalog-feed-v2.json", RUNTIME).href,
            enableWebGpu: false,
            minCornerConfidence: MIN_CORNER_CONFIDENCE,
          });
        } catch (error) {
          this.fail(error);
        }
      },

      onWorkerMessage(message) {
        if (message.type === "progress") {
          if (STAGE_LABELS[message.stage]) {
            this.loadMessage = STAGE_LABELS[message.stage];
            this.loadRatio = Number.isFinite(message.ratio) ? message.ratio : 0;
          }
        } else if (message.type === "ready") {
          this.phase = "ready";
          this.status = this.mode === "live"
            ? "Ready. Start the camera and hold a card in view."
            : "Ready. Take a photo of a card.";
        } else if (message.type === "result") {
          this._busy = false;
          this.onResult(message);
        } else if (message.type === "error") {
          this._busy = false;
          this._pendingPhoto = false;
          if (this.phase === "ready") {
            this.status = "That frame could not be read: " + message.message;
          } else {
            this.fail(new Error(message.message));
          }
        }
      },

      fail(error) {
        this.stopCamera();
        this.phase = "error";
        this.errorMessage = error?.message || String(error);
      },

      async detail(response) {
        try {
          const body = await response.json();
          if (body && typeof body.detail === "string") return body.detail;
        } catch (_error) {
          // not JSON; fall through to the status line
        }
        return "Request failed (" + response.status + ").";
      },

      // --- camera ------------------------------------------------------------------------------

      async startCamera() {
        if (this.cameraOn || this.phase !== "ready") return;
        const video = this.$refs.video;
        const constraints = {
          audio: false,
          video: this.cameraId
            ? { deviceId: { exact: this.cameraId }, width: { ideal: 1280 }, height: { ideal: 720 } }
            : { facingMode: "environment", width: { ideal: 1280 }, height: { ideal: 720 } },
        };
        try {
          this._stream = await navigator.mediaDevices.getUserMedia(constraints);
        } catch (error) {
          this.status = error?.name === "NotAllowedError"
            ? "Camera access was refused. Allow it for this site, or use photo mode."
            : "No camera could be opened. You can still use photo mode.";
          return;
        }
        video.srcObject = this._stream;
        await video.play().catch(() => {});
        this.cameraOn = true;
        this.status = "Hold a card in view.";

        const track = this._stream.getVideoTracks()[0];
        const settings = track.getSettings ? track.getSettings() : {};
        if (settings.deviceId) this.cameraId = settings.deviceId;
        const capabilities = track.getCapabilities ? track.getCapabilities() : {};
        this.torchAvailable = Boolean(capabilities.torch);
        this.torchOn = false;
        this.focusModes = Array.isArray(capabilities.focusMode) ? capabilities.focusMode : [];
        if (this.focusModes.includes("continuous")) {
          // Some phones open the camera with focus fixed; ask for autofocus where it can be asked.
          track.applyConstraints({ advanced: [{ focusMode: "continuous" }] }).catch(() => {});
        }
        // Device labels are only filled in once permission has been granted.
        const devices = await navigator.mediaDevices.enumerateDevices().catch(() => []);
        this.cameras = cameraChoices(devices.filter((device) => device.kind === "videoinput"));
        this.save();
        this.resetStreak();
        this.tick();
      },

      stopCamera() {
        window.clearTimeout(this._timer);
        this._timer = null;
        if (this._stream) {
          this._stream.getTracks().forEach((track) => track.stop());
          this._stream = null;
        }
        if (this.$refs.video) this.$refs.video.srcObject = null;
        if (this.cameraOn) this.status = "Camera stopped.";
        this.cameraOn = false;
        this.torchAvailable = false;
        this.torchOn = false;
        this.focusModes = [];
        this.focusRing.show = false;
        this.clearOverlay();
      },

      // Tap (or click) the picture to focus there. Focus is the camera's to control, and a page
      // can only ask through the track's constraints, which today means Chrome on Android; other
      // browsers expose nothing, so there the tap can only say so.
      async focusAt(event) {
        if (!this.cameraOn || !this._stream) return;
        const box = this.$refs.video.getBoundingClientRect();
        if (!box.width || !box.height) return;
        // A keyboard activation carries no position (detail is 0): focus on the middle.
        const pointed = event.detail !== 0;
        const x = pointed ? Math.min(1, Math.max(0, (event.clientX - box.left) / box.width)) : 0.5;
        const y = pointed ? Math.min(1, Math.max(0, (event.clientY - box.top) / box.height)) : 0.5;
        this.focusRing = { x, y, show: true };
        window.clearTimeout(this._focusTimer);
        this._focusTimer = window.setTimeout(() => { this.focusRing.show = false; }, 900);

        const track = this._stream.getVideoTracks()[0];
        const modes = this.focusModes;
        let refocus = "";
        if (modes.includes("single-shot")) refocus = "single-shot";
        else if (modes.includes("continuous")) refocus = "continuous";
        if (!track || !refocus) {
          this.status = "This browser doesn't let a page focus the camera. Try holding the card "
            + "a little further away, or pick another camera.";
          return;
        }
        const capabilities = track.getCapabilities ? track.getCapabilities() : {};
        const point = capabilities.pointsOfInterest ? { pointsOfInterest: [{ x, y }] } : {};
        try {
          if (refocus === "continuous" && modes.includes("manual")) {
            // No one-shot mode: leaving and re-entering autofocus makes the camera hunt again.
            await track.applyConstraints({ advanced: [{ focusMode: "manual" }] });
          }
          await track.applyConstraints({ advanced: [{ ...point, focusMode: refocus }] });
          this.status = refocus === "single-shot"
            ? "Focus set. Tap the picture again to refocus."
            : "Refocusing.";
        } catch {
          // The camera refused the constraint; nothing is broken, the picture just stays as it is.
          this.status = "The camera would not refocus.";
        }
      },

      async switchCamera() {
        if (!this.cameraOn) return;
        this.stopCamera();
        await this.startCamera();
      },

      async toggleTorch() {
        const track = this._stream?.getVideoTracks()[0];
        if (!track) return;
        try {
          await track.applyConstraints({ advanced: [{ torch: !this.torchOn }] });
          this.torchOn = !this.torchOn;
        } catch {
          // The camera advertised a light it will not switch: stop offering the button.
          this.torchAvailable = false;
        }
      },

      setMode(mode) {
        if (mode === "live" && !this.canLive) return;
        if (mode !== "live") this.stopCamera();
        this.mode = mode;
        this.lastMatch = null;
        this.status = mode === "live"
          ? "Start the camera and hold a card in view."
          : "Take a photo of a card.";
      },

      tick() {
        window.clearTimeout(this._timer);
        if (!this.cameraOn) return;
        this._timer = window.setTimeout(() => this.tick(), FRAME_INTERVAL_MS);
        const video = this.$refs.video;
        if (this._busy || !video.videoWidth || video.readyState < 2) return;
        this._busy = true;
        createImageBitmap(video).then(
          (bitmap) => this._worker.postMessage({ type: "frame", bitmap }, [bitmap]),
          () => { this._busy = false; },
        );
      },

      async onPhoto(event) {
        const file = event.target.files?.[0];
        event.target.value = "";
        if (!file || this.phase !== "ready" || this._busy) return;
        let bitmap;
        try {
          bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
        } catch (_error) {
          this.status = "That file could not be read as an image.";
          return;
        }
        this._busy = true;
        this._pendingPhoto = true;
        this.status = "Reading the photo…";
        this._worker.postMessage({ type: "frame", bitmap }, [bitmap]);
      },

      // --- deciding what counts as a scan ------------------------------------------------------

      resetStreak() {
        this._streak = [];
        this._lastKey = "";
        this._emptyFrames = 0;
      },

      onResult(result) {
        const matched = Boolean(
          result.cardPresent && result.cornersValid && result.cardId
          && Number.isFinite(result.score) && result.score >= MATCH_THRESHOLD,
        );

        if (this._pendingPhoto) {
          // A photo is one deliberate frame: there is no second frame to agree with it.
          this._pendingPhoto = false;
          if (matched) {
            this.accept(result);
          } else if (!result.cardPresent || !result.cornersValid) {
            this.status = "No card found in that photo. Fill the frame with one card and retry.";
          } else {
            this.status = "Not sure what that card is. Try again with less glare.";
          }
          return;
        }
        if (!this.cameraOn) return;
        this.drawOverlay(result, matched);

        if (!result.cardPresent || !result.cornersValid) {
          this._streak = [];
          this._emptyFrames += 1;
          if (this._emptyFrames >= EMPTY_FRAMES_TO_REARM) this._lastKey = "";
          this.status = "Looking for a card…";
          return;
        }
        this._emptyFrames = 0;
        if (!matched) {
          this._streak = [];
          this.status = "Card in view; hold it steady…";
          return;
        }

        // The same card across printings shares an oracle id, and neighbouring printings can swap
        // places from frame to frame; count agreement on the card, then keep the best printing.
        const key = result.secondaryId || result.cardId;
        if (this._streak.length && this._streak[0].key !== key) this._streak = [];
        this._streak.push({ key, result });
        if (this._streak.length < MATCH_STREAK) return;

        const best = this._streak.reduce(
          (a, b) => (b.result.score > a.result.score ? b : a), this._streak[0],
        );
        this._streak = [];
        if (key === this._lastKey) {
          this.status = "Already added. Take it out of view to scan another copy.";
          return;
        }
        this._lastKey = key;
        this.accept(best.result);
      },

      accept(result) {
        this.lastMatch = { name: result.cardName || "Card", score: result.score };
        this.status = "Added " + (result.cardName || "a card") + ".";
        this.addToTray(result.cardId);
        this.beep();
      },

      beep() {
        if (navigator.vibrate) navigator.vibrate(40);
        if (!this.sound) return;
        try {
          const AudioContext = window.AudioContext || window.webkitAudioContext;
          this._audio = this._audio || new AudioContext();
          const oscillator = this._audio.createOscillator();
          const gain = this._audio.createGain();
          oscillator.frequency.value = 880;
          gain.gain.setValueAtTime(0.08, this._audio.currentTime);
          gain.gain.exponentialRampToValueAtTime(0.0001, this._audio.currentTime + 0.12);
          oscillator.connect(gain).connect(this._audio.destination);
          oscillator.start();
          oscillator.stop(this._audio.currentTime + 0.12);
        } catch (_error) {
          // sound is a nicety; never let it break a scan
        }
      },

      drawOverlay(result, matched) {
        const canvas = this.$refs.overlay;
        const video = this.$refs.video;
        if (!canvas || !video.videoWidth) return;
        if (canvas.width !== video.videoWidth || canvas.height !== video.videoHeight) {
          canvas.width = video.videoWidth;
          canvas.height = video.videoHeight;
        }
        const context = canvas.getContext("2d");
        context.clearRect(0, 0, canvas.width, canvas.height);
        if (!result.cardPresent || !result.cornersValid || !Array.isArray(result.corners)) return;
        context.lineWidth = Math.max(3, canvas.width / 240);
        context.strokeStyle = matched ? "#22c55e" : "#f59e0b";
        context.beginPath();
        result.corners.forEach((corner, index) => {
          const x = corner[0] * canvas.width;
          const y = corner[1] * canvas.height;
          if (index === 0) context.moveTo(x, y);
          else context.lineTo(x, y);
        });
        context.closePath();
        context.stroke();
      },

      clearOverlay() {
        const canvas = this.$refs.overlay;
        if (canvas) canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);
      },

      // --- tray --------------------------------------------------------------------------------

      save() {
        try {
          window.localStorage.setItem(STORAGE_KEY, JSON.stringify({
            tray: this.tray.map((row) => ({
              key: row.key, id: row.id, quantity: row.quantity, finish: row.finish,
            })),
            trayKey: this.trayKey,
            location: this.location,
            finish: this.finish,
            condition: this.condition,
            language: this.language,
            cameraId: this.cameraId,
            sound: this.sound,
          }));
        } catch (_error) {
          // storage full or disabled: the tray still works for this visit
        }
      },

      addToTray(id) {
        this.committed = null;
        this.commitError = "";
        if (!this.trayKey) this.trayKey = randomId();
        const index = this.tray.findIndex((row) => row.id === id && row.finish === this.finish);
        if (index >= 0) {
          const [row] = this.tray.splice(index, 1);
          row.quantity += 1;
          this.tray.unshift(row);
        } else {
          this.tray.unshift({
            key: randomId(), id, quantity: 1, finish: this.finish, card: null, unknown: false,
          });
          void this.describe([id]);
        }
        this.save();
      },

      async describe(ids) {
        const unique = Array.from(new Set(ids));
        const batches = [];
        for (let start = 0; start < unique.length; start += LOOKUP_BATCH) {
          batches.push(unique.slice(start, start + LOOKUP_BATCH));
        }
        await Promise.all(batches.map((batch) => this.describeBatch(batch)));
      },

      async describeBatch(batch) {
        const query = batch.map((id) => "id=" + encodeURIComponent(id)).join("&");
        try {
          const response = await fetch("/scan/lookup?" + query);
          if (!response.ok) return;
          const body = await response.json();
          const cards = new Map(body.cards.map((card) => [card.scryfall_id, card]));
          const unknown = new Set(body.unknown);
          this.tray.forEach((row) => {
            if (cards.has(row.id)) this.applyCard(row, cards.get(row.id));
            else if (unknown.has(row.id)) row.unknown = true;
          });
        } catch {
          // Offline or interrupted: rows keep their placeholder and can still be removed.
        }
      },

      applyCard(row, card) {
        row.card = card;
        row.unknown = false;
        // A printing that does not exist in the chosen finish cannot be filed as one.
        if (!card.finishes.includes(row.finish)) row.finish = card.finishes[0];
      },

      setQuantity(row, quantity) {
        row.quantity = Math.max(1, Math.min(999, Math.floor(Number(quantity) || 1)));
        this.save();
      },

      removeRow(row) {
        this.tray = this.tray.filter((other) => other.key !== row.key);
        if (!this.tray.length) this.trayKey = "";
        this.save();
      },

      clearTray() {
        this.tray = [];
        this.trayKey = "";
        this.save();
      },

      get totalCards() {
        return this.tray.reduce((sum, row) => sum + row.quantity, 0);
      },

      get readyRows() {
        return this.tray.filter((row) => row.card);
      },

      get unknownRows() {
        return this.tray.filter((row) => row.unknown);
      },

      // --- wrong printing ----------------------------------------------------------------------

      async openPicker(row) {
        this.picker = { open: true, rowKey: row.key, loading: true, printings: [], error: "" };
        try {
          const response = await fetch("/scan/printings/" + encodeURIComponent(row.id));
          if (!response.ok) throw new Error(await this.detail(response));
          this.picker.printings = (await response.json()).printings;
        } catch (error) {
          this.picker.error = error.message;
        } finally {
          this.picker.loading = false;
        }
      },

      choosePrinting(card) {
        const row = this.tray.find((other) => other.key === this.picker.rowKey);
        this.picker.open = false;
        if (!row) return;
        row.id = card.scryfall_id;
        this.applyCard(row, card);
        // Folding into an existing row keeps one line per printing and finish.
        const twin = this.tray.find(
          (other) => other.key !== row.key && other.id === row.id && other.finish === row.finish,
        );
        if (twin) {
          twin.quantity += row.quantity;
          this.tray = this.tray.filter((other) => other.key !== row.key);
        }
        this.save();
      },

      // --- commit ------------------------------------------------------------------------------

      async commit() {
        const rows = this.readyRows;
        if (!rows.length || this.committing || this.readOnly) return;
        if (rows.length > this.maxRows) {
          this.commitError = "A tray can hold " + this.maxRows + " different cards at most.";
          return;
        }
        this.committing = true;
        this.commitError = "";
        try {
          const response = await fetch("/scan/commit", {
            method: "POST",
            // The key belongs to this tray, so pressing Add twice — or retrying after the
            // connection dropped mid-request — cannot add the cards twice.
            headers: { "Content-Type": "application/json", "Idempotency-Key": this.trayKey },
            body: JSON.stringify({
              location: this.location.trim() || null,
              rows: rows.map((row) => ({
                scryfall_id: row.id,
                quantity: row.quantity,
                finish: row.finish,
                condition: this.condition || null,
                language: this.language || null,
              })),
            }),
          });
          if (!response.ok) throw new Error(await this.detail(response));
          this.committed = await response.json();
          // Rows this database could not describe were not sent; keep them in view.
          this.tray = this.tray.filter((row) => !row.card);
          this.trayKey = this.tray.length ? randomId() : "";
          this.save();
        } catch (error) {
          this.commitError = error.message;
        } finally {
          this.committing = false;
        }
      },
    };
  }

  document.addEventListener("alpine:init", () => {
    window.Alpine.data("scanPage", scanPage);
  });
})();
