using System;
using System.Collections;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using Microsoft.Win32.SafeHandles;

public sealed class FurnaceWorkload : IDisposable
{
    const ulong Magic = 0x4655524e41434558UL;
    const ulong Identity = 0x0002000046583033UL;
    const ulong Ring = 0x10000, Sg = 0x10100, Payload0 = 0x10303, Payload1 = 0x1053d;
    const ulong RingTable = 0x10000, SgTable = 0x10800, PayloadBase = 0x14000, DdrEnd = 0x30000;
    const int ResultBytes = 103;
    static readonly byte[] DefaultKey = Hex("6d5a56da255b0ec24167253d43a38fb0d0ca2bcbae7b30b477cb2da38030f20c6a42b73bbeac01fa00");
    static readonly byte[] Udp = Hex("00112233445566778899aabb0800450000330001000040118e82c0000201c633640204d210e1001f0000");
    static readonly string[] VectorOrder = {
        "one_byte", "nine_split", "udp_cross_beat", "crc_edges_ipv6_classifier",
        "sg_reject_recover", "ring_wrap_multi_queue", "sg_4096_sequence", "sg_9216_sequence",
        "crc_standard_answers", "crc_tail_01_31", "crc_tail_32_63", "crc_bitflip"
    };
    readonly SafeFileHandle handle;
    readonly IntPtr bar;
    readonly List<object> observations = new List<object>();
    List<object> transactions;

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    static extern SafeFileHandle CreateFileW(string path, uint access, uint share, IntPtr security,
        uint disposition, uint flags, IntPtr template);

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool DeviceIoControl(SafeFileHandle device, uint code, IntPtr input,
        uint inputSize, [Out] byte[] output, uint outputSize, out uint returned, IntPtr overlapped);

    FurnaceWorkload(string device)
    {
        Require(device.StartsWith(@"\\?\PCI#", StringComparison.OrdinalIgnoreCase), "Invalid PCI device path.");
        Require(IntPtr.Size == 8, "An x64 process is required to map BAR0.");
        handle = CreateFileW(device, 0xc0000000U, 3U, IntPtr.Zero, 3U, 0U, IntPtr.Zero);
        if (handle.IsInvalid) {
            int error = Marshal.GetLastWin32Error();
            handle.Dispose();
            throw new Win32Exception(error, "PCI device open failed");
        }
        try {
            uint returned;
            byte[] response = new byte[16];
            if (!DeviceIoControl(handle, 0xb0b28004U, IntPtr.Zero, 0, response, 16, out returned, IntPtr.Zero))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "BAR0 map failed");
            Require(returned == 16 && BitConverter.ToInt64(response, 0) != 0, "Invalid BAR0 map response.");
            bar = new IntPtr(BitConverter.ToInt64(response, 0));
        } catch {
            handle.Dispose();
            throw;
        }
    }

    public void Dispose() { handle.Dispose(); }

    static void Require(bool condition, string message)
    {
        if (!condition) throw new InvalidDataException(message);
    }

    static byte[] Hex(string value)
    {
        Require(value.Length % 2 == 0, "Odd-length fixture hex.");
        byte[] bytes = new byte[value.Length / 2];
        for (int i = 0; i < bytes.Length; i++)
            bytes[i] = byte.Parse(value.Substring(2 * i, 2), NumberStyles.HexNumber, CultureInfo.InvariantCulture);
        return bytes;
    }

    static string LowerHex(byte[] bytes) { return BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant(); }
    static string WordHex(ulong value) { return "0x" + value.ToString("x16", CultureInfo.InvariantCulture); }

    void Observe(string op, int reg, ulong value)
    {
        object item = new Dictionary<string, object> {
            { "Utc", DateTime.UtcNow.ToString("o", CultureInfo.InvariantCulture) },
            { "Operation", op }, { "Register", reg }, { "ValueHex", WordHex(value) }
        };
        if (transactions == null) observations.Add(item);
        else transactions.Add(item);
    }

    IntPtr Address(int index) { return IntPtr.Add(bar, 0x800000 + 8 * index); }

    ulong Read(int index, bool record = true)
    {
        Thread.MemoryBarrier();
        ulong value = unchecked((ulong)Marshal.ReadInt64(Address(index)));
        Thread.MemoryBarrier();
        if (record) Observe("read", index, value);
        return value;
    }

    void Write(int index, ulong value, bool record = true)
    {
        Thread.MemoryBarrier();
        Marshal.WriteInt64(Address(index), unchecked((long)value));
        Thread.MemoryBarrier();
        if (record) Observe("write", index, value);
    }

    ulong Command(ulong command, bool result, bool recordStart = true)
    {
        uint sequence = (uint)Read(22, recordStart);
        Require((Read(2, recordStart) & 9) == 0, "Previous command or result still owned.");
        Write(3, command);
        Stopwatch timer = Stopwatch.StartNew();
        ulong state = 0, completion = sequence;
        while (timer.ElapsedMilliseconds < 5000) {
            completion = Read(22, false);
            if ((uint)completion == unchecked(sequence + 1U)) {
                state = Read(2, false);
                Observe("read", 2, state);
                Observe("read", 22, completion);
                Require((state & 7) == 2 && (completion >> 32) == 0,
                        "Role command failed: " + command + " state=" + WordHex(state) + " sequence=" + WordHex(completion));
                Require(((state & 8) != 0) == result, "Unexpected result ownership.");
                ulong cycles = Read(21);
                Require(cycles > 0 && cycles <= long.MaxValue, "Missing hardware cycle count.");
                return cycles;
            }
            Require((uint)completion == sequence, "More than one command retired.");
            Thread.Sleep(1);
        }
        throw new TimeoutException("Role command did not retire: " + command +
                                   " state=" + WordHex(Read(2)) + " sequence=" + WordHex(completion));
    }

    static void Put(byte[] bytes, int offset, ulong value, int width)
    {
        for (int i = 0; i < width; i++) bytes[offset + i] = (byte)(value >> (8 * i));
    }

    void Store(ulong addr, byte[] bytes, int first, int count, bool recordLanes = true)
    {
        Require(addr >= RingTable && addr + (ulong)count <= DdrEnd, "Write outside owned DDR window.");
        for (int done = 0; done < count;) {
            ulong start = addr + (ulong)done;
            int chunk = Math.Min(64 - (int)(start % 64), count - done);
            Write(4, start);
            Write(5, (ulong)chunk);
            for (int lane = 0; lane < chunk; lane += 8) {
                ulong word = 0;
                for (int i = 0; i < 8 && lane + i < chunk; i++)
                    word |= (ulong)bytes[first + done + lane + i] << (8 * i);
                Write(8 + lane / 8, word, recordLanes);
            }
            // Each staged beat records retirement and cycles, not the repeated idle precheck.
            Command(2, false, recordStart: false);
            done += chunk;
        }
    }

    static int Number(Dictionary<string, object> obj, string key, int min, int max)
    {
        int value = (int)obj[key];
        Require(value >= min && value <= max, "Invalid input " + key);
        return value;
    }

    object ExecuteLegacy(Dictionary<string, object> vector)
    {
        var input = (Dictionary<string, object>)vector["inputs"];
        int kind = Number(input, "kind", 0, 1), count = Number(input, "count", 1, 65);
        int split = Number(input, "split", 0, count - 1), queue = Number(input, "queue", 0, 7);
        int seed = Number(input, "seed", 0, 255), step = Number(input, "step", 0, 255);
        int cookie = Number(input, "cookie", 0, Int32.MaxValue);
        Require(Number(input, "declared_count", 1, 65) == count && (kind == 0 || count == 65),
                "Unsupported managed vector geometry.");
        byte[] payload = new byte[count], descriptor = new byte[32], sg = new byte[split == 0 ? 16 : 32];
        for (int i = 0; i < count; i++) payload[i] = (byte)(seed + i * step);
        if (kind == 1) Array.Copy(Udp, payload, Udp.Length);
        Put(descriptor, 0, Sg, 8);
        Put(descriptor, 8, (ulong)count, 4);
        descriptor[12] = (byte)(split == 0 ? 1 : 2);
        Put(descriptor, 16, (ulong)cookie, 4);
        Put(sg, 0, Payload0, 8);
        Put(sg, 8, (ulong)(split == 0 ? count : split), 4);
        transactions = new List<object>();
        Store(Payload0, payload, 0, split == 0 ? count : split);
        if (split != 0) {
            Put(sg, 16, Payload1, 8);
            Put(sg, 24, (ulong)(count - split), 4);
            Store(Payload1, payload, split, count - split);
        }
        Store(Sg, sg, 0, sg.Length);
        Store(Ring, descriptor, 0, descriptor.Length);

        Write(5, 0);
        Write(16, Ring);
        Write(17, 256UL << 32 | 256UL << 16 | 1UL << 4 | 8UL | (ulong)(uint)queue);
        Write(18, 0x01000000U);
        Command(3, false);
        Require(Read(23) == (ulong)queue << 3, "Wrong queue configuration response.");
        Write(19, 1);
        ulong cycles = Command(4, true);
        Require(Read(23) == (ulong)queue << 3, "Wrong producer response.");
        byte[] row = new byte[31];
        ulong crc32 = Read(24), crc64 = Read(25), meta = Read(26), info = Read(27), cpl = Read(28);
        Require(crc32 <= UInt32.MaxValue && info >> 24 == 0 && ((info >> 8) & 0xffffUL) == (ulong)queue &&
                ((cpl >> 32) == (ulong)cookie) && (uint)cpl == count, "Invalid physical completion.");
        Put(row, 0, crc32, 4);
        Put(row, 4, crc64, 8);
        Put(row, 12, meta, 8);
        Put(row, 20, info, 3);
        Put(row, 23, cpl, 8);
        Write(20, 1);
        Require((Read(2) & 15) == 2, "Result ACK did not release ownership.");
        var output = new Dictionary<string, object> {
            { "id", (string)vector["id"] }, { "cycles", (long)cycles },
            { "transactions", transactions }, { "output_hex", LowerHex(row) }
        };
        transactions = null;
        return output;
    }

    sealed class Source
    {
        public readonly byte[] SgEntries;
        public readonly List<KeyValuePair<ulong, byte[]>> Segments = new List<KeyValuePair<ulong, byte[]>>();
        public readonly int Size;
        public readonly bool HasEmpty;

        public Source(IList entries, List<KeyValuePair<ulong, ulong>> occupied)
        {
            Require(entries.Count >= 1 && entries.Count <= 16, "Invalid source SG geometry.");
            SgEntries = new byte[16 * entries.Count];
            for (int i = 0; i < entries.Count; i++) {
                var entry = (IList)entries[i];
                Require(entry.Count == 2, "Invalid SG source entry.");
                int start = (int)entry[0];
                byte[] data = Hex((string)entry[1]);
                Require(start >= (int)PayloadBase && start < (int)DdrEnd && data.Length <= (int)DdrEnd - start,
                        "SG source outside owned payload storage.");
                ulong address = (ulong)start, end = address + (ulong)data.Length;
                if (data.Length > 0) {
                    foreach (var range in occupied)
                        Require(end <= range.Key || address >= range.Value, "Overlapping staged payload sources.");
                    occupied.Add(new KeyValuePair<ulong, ulong>(address, end));
                }
                HasEmpty |= data.Length == 0;
                Size += data.Length;
                Segments.Add(new KeyValuePair<ulong, byte[]>(address, data));
                Put(SgEntries, i * 16, address, 8);
                Put(SgEntries, i * 16 + 8, (ulong)data.Length, 4);
            }
        }
    }

    sealed class Descriptor
    {
        public readonly int Count, Status;
        public readonly uint Cookie;
        public readonly byte[] Bytes = new byte[32];

        public Descriptor(IList row, List<Source> sources)
        {
            Require(row.Count == 4, "Invalid descriptor stimulus.");
            int source = (int)row[0], segments = (int)row[2], cookie = (int)row[3];
            Count = (int)row[1];
            Require(Count >= 0 && Count <= 9217 && segments >= 1 && segments <= 32 && cookie >= 0,
                    "Descriptor stimulus is outside the admitted bounds.");
            Cookie = (uint)cookie;
            if (Count == 0 || Count > 9216 || segments > 16) {
                Require(source == -1, "Rejected descriptor must not stage a payload source.");
                Status = 1;
            } else {
                Require(source >= 0 && source < sources.Count && sources[source].Segments.Count == segments,
                        "Descriptor and staged SG table disagree.");
                Status = sources[source].HasEmpty || sources[source].Size != Count ? 2 : 0;
            }
            Put(Bytes, 0, SgTable + 256UL * (ulong)Math.Max(source, 0), 8);
            Put(Bytes, 8, (ulong)Count, 4);
            Bytes[12] = (byte)segments;
            Put(Bytes, 16, Cookie, 4);
        }
    }

    void WriteWords(int first, byte[] data, int length)
    {
        for (int offset = 0; offset < length; offset += 8)
            Write(first + offset / 8, BitConverter.ToUInt64(data, offset));
    }

    void ConfigureKey(byte[] key)
    {
        Require(key.Length == 41, "Wrong Toeplitz key width.");
        byte[] staging = new byte[48];
        for (int i = 0; i < key.Length; i++) staging[i] = key[key.Length - 1 - i];
        WriteWords(8, staging, staging.Length);
        ConfigureX2(1UL << 6);
    }

    void ConfigureX2(ulong config)
    {
        Write(30, config);
        Command(5, false);
    }

    void ConfigureClassifier(Dictionary<string, object> classifier)
    {
        ConfigureX2(2UL << 6);
        ConfigureKey(Hex((string)classifier["rss_key_hex"]));
        ConfigureX2((ulong)Number(classifier, "default_action", 0, Int32.MaxValue) << 32 | 3UL << 6);
        foreach (Dictionary<string, object> rule in (IList)classifier["rules"]) {
            byte[] mask = Hex((string)rule["mask_le_hex"]), value = Hex((string)rule["value_le_hex"]);
            Require(mask.Length == 64 && value.Length == 64, "Wrong classifier mask or value width.");
            WriteWords(8, mask, mask.Length);
            WriteWords(40, value, value.Length);
            ConfigureX2((ulong)Number(rule, "action", 0, Int32.MaxValue) << 32 |
                        1UL << 8 | (ulong)(uint)Number(rule, "index", 0, 63));
        }
    }

    void ReadPacket(MemoryStream output, Descriptor descriptor, int queue, ref long credited)
    {
        byte[] row = new byte[ResultBytes];
        ulong crc32 = Read(24), crc64 = Read(25), meta = Read(26), info = Read(27), cpl = Read(28);
        ulong classifier = Read(29);
        int bytes = descriptor.Status == 0 ? descriptor.Count : 0;
        Require(crc32 <= UInt32.MaxValue && (info & ~15UL) == ((ulong)descriptor.Status << 16 | (ulong)queue << 8) &&
                (cpl >> 32) == descriptor.Cookie && (uint)cpl == bytes && (uint)meta == bytes &&
                ((classifier & 0xFFFFFFC0UL) == 0), "Out-of-order or invalid descriptor result.");
        Put(row, 0, crc32, 4);
        Put(row, 4, crc64, 8);
        Put(row, 12, meta, 8);
        Put(row, 20, info, 3);
        Put(row, 23, cpl, 8);
        for (int i = 0; i < 8; i++) Put(row, 31 + 8 * i, Read(32 + i), 8);
        Put(row, 95, classifier, 8);
        if (descriptor.Status != 0) {
            Require(crc32 == 0 && crc64 == 0 && meta == 0 && (info & 15) == 0 && classifier == 0,
                    "Rejected descriptor latched CRC or metadata.");
            for (int i = 31; i < 95; i++) Require(row[i] == 0, "Rejected descriptor latched a parser header.");
        }
        output.Write(row, 0, row.Length);
        credited += (uint)cpl;
        Write(20, 1);
    }

    ulong Post(int queue, uint producer, List<Descriptor> batch, MemoryStream output, ref long credited)
    {
        uint sequence = (uint)Read(22);
        Require((Read(2) & 9) == 0, "Previous producer or result still owned.");
        Write(19, producer);
        Write(3, 4);
        uint next = unchecked(sequence + 1U);
        int cursor = 0;
        uint error = batch.Count == 0 ? 5U : batch.Exists(d => d.Status != 0) ? 6U : 0U;
        var timer = Stopwatch.StartNew();
        while (timer.ElapsedMilliseconds < 5000) {
            ulong state = Read(2, false);
            if ((state & 8) != 0) {
                Observe("read", 2, state);
                Require(cursor < batch.Count, "Producer exposed an extra result.");
                ReadPacket(output, batch[cursor++], queue, ref credited);
                continue;
            }
            ulong completion = Read(22, false);
            Require((uint)completion == sequence || (uint)completion == next,
                    "Producer advanced command sequence more than once.");
            if ((uint)completion == next) {
                state = Read(2, false);
                if ((state & 8) != 0) continue;
                Observe("read", 2, state);
                Observe("read", 22, completion);
                Require(cursor == batch.Count && state == (error == 0 ? 2UL : 6UL) &&
                        (completion >> 32) == error, "Producer retired with missing results or wrong role status.");
                Require(Read(23) == ((ulong)queue << 3 | (batch.Count == 0 ? 2UL : 0UL)),
                        "Wrong producer control response.");
                ulong cycles = Read(21);
                Require(cycles > 0 && cycles <= long.MaxValue, "Missing producer cycles.");
                return cycles;
            }
            Thread.Sleep(1);
        }
        throw new TimeoutException("Producer did not retire on queue " + queue + " sequence " + producer);
    }

    object ExecuteGen3(Dictionary<string, object> vector)
    {
        string id = (string)vector["id"];
        var input = (Dictionary<string, object>)vector["inputs"];
        Require(Number(input, "schema", 3, 3) == 3, "Unexpected Gen-3 schema.");
        var occupied = new List<KeyValuePair<ulong, ulong>>();
        var sources = new List<Source>();
        foreach (IList entries in (IList)input["sources"]) sources.Add(new Source(entries, occupied));
        Require(sources.Count > 0 && SgTable + 256UL * (ulong)sources.Count <= PayloadBase,
                "SG table exceeds owned storage.");
        var settings = new Dictionary<int, ulong>();
        var depths = new int[8];
        var retired = new uint[8];
        transactions = new List<object>();
        for (int i = 0; i < sources.Count; i++) {
            Source source = sources[i];
            foreach (var segment in source.Segments)
                Store(segment.Key, segment.Value, 0, segment.Value.Length, false);
            Store(SgTable + (ulong)i * 256, source.SgEntries, 0, source.SgEntries.Length);
        }
        Write(5, 0);
        foreach (IList ring in (IList)input["rings"]) {
            Require(ring.Count == 2, "Wrong ring fixture geometry.");
            int queue = (int)ring[0], depth = (int)ring[1];
            Require(queue >= 0 && queue < 8 && depth >= 1 && depth <= 8 && depths[queue] == 0,
                    "Duplicate queue or invalid ring.");
            depths[queue] = depth;
            ulong config = 16384UL << 32 | 16384UL << 16 | (ulong)(uint)depth << 4 | 8UL | (ulong)(uint)queue;
            settings.Add(queue, config);
            Write(16, RingTable + 256UL * (ulong)queue);
            Write(17, config);
            Write(18, 0x01000000U);
            Command(3, false);
            Require(Read(23) == (ulong)queue << 3, "Wrong queue configuration response.");
        }
        object classifier;
        bool configured = input.TryGetValue("classifier", out classifier);
        if (configured) ConfigureClassifier((Dictionary<string, object>)classifier);

        long credited = 0;
        ulong cycles = 0;
        byte[] result;
        var cookies = new HashSet<uint>();
        using (var output = new MemoryStream()) {
            foreach (Dictionary<string, object> step in (IList)input["steps"]) {
                int queue = Number(step, "queue", 0, 7), depth = depths[queue];
                Require(depth > 0, "Producer targets an unconfigured queue.");
                uint producer = (uint)Number(step, "producer", 1, Int32.MaxValue);
                uint advance = unchecked(producer - retired[queue]);
                var batch = new List<Descriptor>();
                foreach (IList entry in (IList)step["descriptors"]) {
                    var descriptor = new Descriptor(entry, sources);
                    Require(cookies.Add(descriptor.Cookie), "Repeated descriptor cookie.");
                    batch.Add(descriptor);
                }
                Require(batch.Count == 0 ? advance > depth : advance == batch.Count && batch.Count <= depth,
                        "Producer advance does not match the ring contract.");
                for (int i = 0; i < batch.Count; i++) {
                    ulong slot = (retired[queue] + (uint)i) % (uint)depth;
                    byte[] data = batch[i].Bytes;
                    Store(RingTable + (ulong)queue * 256 + slot * 32, data, 0, data.Length);
                }
                Write(5, 0);
                Write(17, settings[queue]);
                cycles = checked(cycles + Post(queue, producer, batch, output, ref credited));
                if (batch.Count != 0) retired[queue] = producer;
            }
            result = output.ToArray();
        }
        if (configured) {
            ConfigureX2(2UL << 6);
            ConfigureKey(DefaultKey);
            ConfigureX2(3UL << 6);
        }
        Require(cycles > 0 && cycles <= long.MaxValue && result.Length == cookies.Count * ResultBytes && cookies.Count > 0,
                "Incomplete Gen-3 producer evidence.");
        if (id == "crc_bitflip") {
            Require(result.Length == 3 * ResultBytes, "Missing bit-flip results.");
            for (int offset = ResultBytes; offset < result.Length; offset += ResultBytes)
                Require(BitConverter.ToUInt32(result, 0) != BitConverter.ToUInt32(result, offset) &&
                        BitConverter.ToUInt64(result, 4) != BitConverter.ToUInt64(result, offset + 4),
                        "A single-bit change did not change both observed CRCs.");
        }
        var observation = new Dictionary<string, object> {
            { "id", id }, { "cycles", (long)cycles }, { "confirmed_bytes", credited },
            { "transactions", transactions }, { "output_hex", LowerHex(result) }
        };
        transactions = null;
        return observation;
    }

    public static string Run(string device, string identity, string inputPath, string inputHash, string expectedMagic)
    {
        Require(!String.IsNullOrEmpty(identity) && expectedMagic == WordHex(Magic), "Invalid run identity or magic binding.");
        byte[] staged = File.ReadAllBytes(inputPath);
        using (SHA256 sha = SHA256.Create())
            Require(LowerHex(sha.ComputeHash(staged)) == inputHash, "Staged input SHA-256 mismatch.");
        var serializer = new JavaScriptSerializer { MaxJsonLength = Int32.MaxValue };
        var root = serializer.Deserialize<Dictionary<string, object>>(Encoding.UTF8.GetString(staged));
        Require((int)root["schema"] == 1 && (string)root["workload_protocol"] == "softreg-readback/v1",
                "Staged input envelope mismatch.");
        var inputs = (IList)root["runs"];
        Require(inputs.Count >= 1 && inputs.Count <= 3, "Invalid run count.");
        var runs = new List<object>();
        int comparisons = 0;
        using (var workload = new FurnaceWorkload(device)) {
            ulong observed = workload.Read(0);
            Require(observed == Magic && workload.Read(1) == Identity && (workload.Read(31) & 1) != 0,
                    "Wrong role identity or DDR not ready.");
            foreach (Dictionary<string, object> run in inputs) {
                var vectors = (IList)run["vectors"];
                Require(vectors.Count == VectorOrder.Length, "Invalid vector count.");
                var results = new List<object>();
                for (int i = 0; i < VectorOrder.Length; i++) {
                    var vector = (Dictionary<string, object>)vectors[i];
                    Require((string)vector["id"] == VectorOrder[i], "Invalid vector order.");
                    results.Add(i < 3 ? workload.ExecuteLegacy(vector) : workload.ExecuteGen3(vector));
                    comparisons++;
                }
                runs.Add(new Dictionary<string, object> { { "vectors", results } });
            }
            return serializer.Serialize(new Dictionary<string, object> {
                { "workload_protocol", "softreg-readback/v1" }, { "passed", true },
                { "hardware_access", true }, { "run_identity", identity }, { "device_path", device },
                { "input_sha256", inputHash }, { "expected_magic", expectedMagic }, { "observed_magic", WordHex(observed) },
                { "comparisons", comparisons }, { "mismatches", 0 }, { "observations", workload.observations }, { "runs", runs }
            });
        }
    }
}
