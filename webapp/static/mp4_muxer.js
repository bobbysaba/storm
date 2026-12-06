// Pure-JS ISO-BMFF (MP4) muxer for WebCodecs H.264 video chunks (D9).
// Builds standard ftyp + moov + mdat boxes with no external dependencies,
// accepting either AVCC length-prefixed chunks (with decoderConfig.description)
// or Annex-B start-code NAL units.
(function (root) {
  "use strict";

  var TIMESCALE = 90000;
  var enc = new TextEncoder();

  function u16(v) {
    return new Uint8Array([(v >>> 8) & 0xff, v & 0xff]);
  }
  function u32(v) {
    return new Uint8Array([(v >>> 24) & 0xff, (v >>> 16) & 0xff, (v >>> 8) & 0xff, v & 0xff]);
  }
  function fourcc(name) {
    return enc.encode(name.slice(0, 4));
  }
  function concat(parts) {
    var total = 0;
    for (var i = 0; i < parts.length; i++) total += parts[i].byteLength;
    var out = new Uint8Array(total);
    var off = 0;
    for (var j = 0; j < parts.length; j++) {
      var p = parts[j] instanceof Uint8Array ? parts[j] : new Uint8Array(parts[j]);
      out.set(p, off);
      off += p.byteLength;
    }
    return out;
  }
  function box(type) {
    var inner = [];
    for (var i = 1; i < arguments.length; i++) inner.push(arguments[i]);
    var body = concat(inner);
    return concat([u32(8 + body.byteLength), fourcc(type), body]);
  }
  function fullBox(type, version, flags) {
    var rest = [new Uint8Array([version & 0xff, (flags >>> 16) & 0xff, (flags >>> 8) & 0xff, flags & 0xff])];
    for (var i = 3; i < arguments.length; i++) rest.push(arguments[i]);
    return box.apply(null, [type].concat(rest));
  }
  function zeros(n) { return new Uint8Array(n); }
  function matrixIdentity() {
    return concat([
      u32(0x00010000), zeros(4), zeros(4),
      zeros(4), u32(0x00010000), zeros(4),
      zeros(4), zeros(4), u32(0x40000000)
    ]);
  }

  // Split Annex-B byte stream into individual NALUs (without start codes).
  function splitAnnexB(bytes) {
    var nalus = [], i = 0, n = bytes.byteLength, start = -1;
    while (i < n) {
      var sc = 0;
      if (i + 3 < n && bytes[i] === 0 && bytes[i + 1] === 0 && bytes[i + 2] === 0 && bytes[i + 3] === 1) sc = 4;
      else if (i + 2 < n && bytes[i] === 0 && bytes[i + 1] === 0 && bytes[i + 2] === 1) sc = 3;
      if (sc > 0) {
        if (start >= 0 && i > start) nalus.push(bytes.subarray(start, i));
        i += sc;
        start = i;
      } else {
        i += 1;
      }
    }
    if (start >= 0 && n > start) nalus.push(bytes.subarray(start, n));
    return nalus;
  }

  function hasAnnexBStartCode(bytes) {
    return (bytes.byteLength >= 4 && bytes[0] === 0 && bytes[1] === 0 && bytes[2] === 0 && bytes[3] === 1) ||
           (bytes.byteLength >= 3 && bytes[0] === 0 && bytes[1] === 0 && bytes[2] === 1);
  }

  // Build AVCDecoderConfigurationRecord (avcC) from raw SPS + PPS NALUs if decoderConfig omitted.
  function buildAvcC(sps, pps) {
    var profile = sps.length > 1 ? sps[1] : 0x42;
    var compat = sps.length > 2 ? sps[2] : 0x00;
    var level = sps.length > 3 ? sps[3] : 0x1f;
    return concat([
      new Uint8Array([1, profile, compat, level, 0xff, 0xe1]),
      u16(sps.byteLength), sps,
      new Uint8Array([1]),
      u16(pps.byteLength), pps
    ]);
  }

  function Mp4Muxer(width, height, fps) {
    this.width = width | 0;
    this.height = height | 0;
    this.fps = Math.max(1, Number(fps) || 30);
    this.avcC = null;
    this.avccInput = false;
    this.samples = []; // { data: Uint8Array, durationTicks: number, key: boolean }
    this._sps = null;
    this._pps = null;
  }

  Mp4Muxer.prototype.setAvcC = function (description) {
    if (!description) return;
    var u8 = description instanceof Uint8Array ? description : new Uint8Array(description);
    // Some browsers pass full avcC record directly; keep if >= 7 bytes starting with version 1
    if (u8.byteLength >= 7 && u8[0] === 1) {
      this.avcC = u8;
      this.avccInput = true;
    }
  };

  Mp4Muxer.prototype.addSample = function (rawBytes, isKey, durationSeconds, description) {
    if (description) this.setAvcC(description);
    var data = rawBytes instanceof Uint8Array ? rawBytes : new Uint8Array(rawBytes);
    if (!this.avccInput && hasAnnexBStartCode(data)) {
      var nalus = splitAnnexB(data);
      var avccParts = [];
      for (var i = 0; i < nalus.length; i++) {
        var nalu = nalus[i];
        var ntype = nalu[0] & 0x1f;
        if (ntype === 7) { this._sps = nalu; continue; }
        if (ntype === 8) { this._pps = nalu; continue; }
        avccParts.push(u32(nalu.byteLength), nalu);
      }
      if (!this.avcC && this._sps && this._pps) {
        this.avcC = buildAvcC(this._sps, this._pps);
      }
      data = concat(avccParts);
    }
    var ticks = Math.max(1, Math.round((durationSeconds || (1 / this.fps)) * TIMESCALE));
    this.samples.push({ data: data, duration: ticks, key: !!isKey });
  };

  Mp4Muxer.prototype.finalize = function () {
    if (!this.samples.length) throw new Error("MP4 muxer received no video samples");
    if (!this.avcC) throw new Error("MP4 muxer did not receive H.264 decoder configuration (avcC)");

    var ftyp = box("ftyp", fourcc("isom"), u32(512), fourcc("isom"), fourcc("iso2"), fourcc("avc1"), fourcc("mp41"));

    var totalTicks = 0;
    for (var i = 0; i < this.samples.length; i++) totalTicks += this.samples[i].duration;

    // stts (run-length encoded sample durations)
    var sttsRuns = [];
    for (var j = 0; j < this.samples.length; j++) {
      var d = this.samples[j].duration;
      if (sttsRuns.length && sttsRuns[sttsRuns.length - 1].delta === d) sttsRuns[sttsRuns.length - 1].count += 1;
      else sttsRuns.push({ count: 1, delta: d });
    }
    var sttsEntries = [u32(sttsRuns.length)];
    for (var k = 0; k < sttsRuns.length; k++) sttsEntries.push(u32(sttsRuns[k].count), u32(sttsRuns[k].delta));
    var stts = fullBox("stts", 0, 0, concat(sttsEntries));

    // stss (sync samples, 1-based)
    var syncIdx = [];
    for (var s = 0; s < this.samples.length; s++) if (this.samples[s].key) syncIdx.push(u32(s + 1));
    var stss = syncIdx.length ? fullBox("stss", 0, 0, u32(syncIdx.length), concat(syncIdx)) : new Uint8Array(0);

    // stsz
    var szParts = [u32(0), u32(this.samples.length)];
    for (var z = 0; z < this.samples.length; z++) szParts.push(u32(this.samples[z].data.byteLength));
    var stsz = fullBox("stsz", 0, 0, concat(szParts));

    // stsc (all chunks hold 1 sample; or 1 single chunk holds all N samples — 1 chunk is compact and fast)
    var stsc = fullBox("stsc", 0, 0, u32(1), u32(1), u32(this.samples.length), u32(1));

    // avc1 visual sample entry + avcC
    var avcCBox = box("avcC", this.avcC);
    var avc1Body = concat([
      zeros(6), u16(1),          // reserved + data_reference_index
      zeros(16),                 // pre_defined / reserved
      u16(this.width), u16(this.height),
      u32(0x00480000), u32(0x00480000), // 72 dpi
      zeros(4), u16(1),          // reserved + frame_count
      zeros(32),                 // compressorname
      u16(0x0018), u16(0xffff),  // depth=24, pre_defined=-1
      avcCBox
    ]);
    var stsd = fullBox("stsd", 0, 0, u32(1), box("avc1", avc1Body));

    var mvhd = fullBox("mvhd", 0, 0,
      u32(0), u32(0), u32(TIMESCALE), u32(totalTicks),
      u32(0x00010000), u16(0x0100), zeros(10),
      matrixIdentity(), zeros(24), u32(2)
    );
    var tkhd = fullBox("tkhd", 0, 3,
      u32(0), u32(0), u32(1), zeros(4), u32(totalTicks),
      zeros(8), u16(0), u16(0), u16(0), zeros(2),
      matrixIdentity(), u32((this.width & 0xffff) << 16), u32((this.height & 0xffff) << 16)
    );
    var mdhd = fullBox("mdhd", 0, 0, u32(0), u32(0), u32(TIMESCALE), u32(totalTicks), u16(0x55c4), u16(0));
    var hdlr = fullBox("hdlr", 0, 0, zeros(4), fourcc("vide"), zeros(12), enc.encode("STORM Video\0"));
    var vmhd = fullBox("vmhd", 0, 1, zeros(8));
    var url = fullBox("url ", 0, 1);
    var dref = fullBox("dref", 0, 0, u32(1), url);
    var dinf = box("dinf", dref);

    // Compute stco chunk offset once the rest of moov size is known
    var stcoDummy = fullBox("stco", 0, 0, u32(1), u32(0));
    var stblDummy = box("stbl", stsd, stts, stss, stsc, stsz, stcoDummy);
    var minfDummy = box("minf", vmhd, dinf, stblDummy);
    var mdiaDummy = box("mdia", mdhd, hdlr, minfDummy);
    var trakDummy = box("trak", tkhd, mdiaDummy);
    var moovDummy = box("moov", mvhd, trakDummy);

    var mdatOffset = ftyp.byteLength + moovDummy.byteLength + 8; // +8 for mdat box header
    var stco = fullBox("stco", 0, 0, u32(1), u32(mdatOffset));
    var stbl = box("stbl", stsd, stts, stss, stsc, stsz, stco);
    var minf = box("minf", vmhd, dinf, stbl);
    var mdia = box("mdia", mdhd, hdlr, minf);
    var trak = box("trak", tkhd, mdia);
    var moov = box("moov", mvhd, trak);

    var sampleBytes = [];
    for (var m = 0; m < this.samples.length; m++) sampleBytes.push(this.samples[m].data);
    var mdat = box("mdat", concat(sampleBytes));
    return concat([ftyp, moov, mdat]);
  };

  // Pick a supported H.264 encoder configuration across Chrome, Safari, Firefox
  // for up to 4K (3840x2160) at the given fps.
  async function pickH264Config(width, height, fps) {
    if (typeof VideoEncoder === "undefined" || typeof VideoFrame === "undefined") {
      throw new Error("This browser does not expose WebCodecs video encoding.");
    }
    var area = width * height;
    var codecs = area > 1920 * 1080
      ? ["avc1.640033", "avc1.4d0033", "avc1.420033", "avc1.640034", "avc1.4d0034"]
      : ["avc1.640028", "avc1.4d0028", "avc1.420028", "avc1.64002a", "avc1.4d002a", "avc1.42001f"];
    if (fps > 30) {
      codecs.unshift(...(area > 1920 * 1080
        ? ["avc1.640034", "avc1.4d0034"]
        : ["avc1.64002a", "avc1.4d002a"]));
      codecs = Array.from(new Set(codecs));
    }
    var bitrate = area > 1920 * 1080 ? 28000000 : (area > 1280 * 720 ? 12000000 : 6000000);
    var accel = ["prefer-hardware", "no-preference"];
    for (var a = 0; a < accel.length; a++) {
      for (var c = 0; c < codecs.length; c++) {
        var cfg = {
          codec: codecs[c],
          width: width,
          height: height,
          bitrate: bitrate,
          framerate: fps,
          hardwareAcceleration: accel[a],
          avc: { format: "avc" }
        };
        try {
          var sup = await VideoEncoder.isConfigSupported(cfg);
          if (sup && sup.supported) return sup.config || cfg;
        } catch (_err) { /* try next */ }
      }
    }
    throw new Error("This browser cannot encode H.264 at " + width + "×" + height + " and " + fps + " fps.");
  }

  root.StormMp4Muxer = {
    Mp4Muxer: Mp4Muxer,
    pickH264Config: pickH264Config
  };
})(window);
