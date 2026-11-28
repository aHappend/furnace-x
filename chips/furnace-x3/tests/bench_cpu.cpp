#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
using Byte = std::uint8_t;
using Clock = std::chrono::steady_clock;
constexpr std::size_t MaxBytes = 65;
constexpr std::size_t Batch = 64;

struct Job {
    std::array<Byte, 32> descriptor{};
    std::array<Byte, 32> sg{};
    std::array<Byte, 2 * (MaxBytes + 8)> memory{};
    unsigned queue{};
};
struct Output {
    std::array<Byte, 31> row{};
    std::array<Byte, MaxBytes> payload{};
    unsigned bytes{};
};

void put(Byte* out, std::uint64_t value, unsigned bytes) {
    for (unsigned i = 0; i < bytes; ++i) out[i] = static_cast<Byte>(value >> (i * 8));
}
std::uint64_t get(const Byte* src, unsigned bytes) {
    std::uint64_t value = 0;
    for (unsigned i = 0; i < bytes; ++i) value |= std::uint64_t(src[i]) << (8 * i);
    return value;
}

template<typename Word, Word Polynomial>
constexpr std::array<Word, 256> crc_table() {
    std::array<Word, 256> table{};
    for (unsigned b = 0; b < table.size(); ++b) {
        Word r = b;
        for (int i = 0; i < 8; ++i) r = (r >> 1) ^ ((r & 1) ? Polynomial : 0);
        table[b] = r;
    }
    return table;
}
constexpr auto Crc32 = crc_table<std::uint32_t, 0x82f63b78U>();
constexpr auto Crc64 = crc_table<std::uint64_t, 0x9a6c9329ac4bc9b5ULL>();
constexpr std::array<Byte, 40> Key{
    0x6d,0x5a,0x56,0xda,0x25,0x5b,0x0e,0xc2,0x41,0x67,0x25,0x3d,0x43,0xa3,0x8f,0xb0,
    0xd0,0xca,0x2b,0xcb,0xae,0x7b,0x30,0xb4,0x77,0xcb,0x2d,0xa3,0x80,0x30,0xf2,0x0c,
    0x6a,0x42,0xb7,0x3b,0xbe,0xac,0x01,0xfa
};

std::uint32_t hash_tuple(const Byte* packet) {
    std::uint32_t window = 0x6d5a56daU, hash = 0;
    for (unsigned bit = 0; bit < 104; ++bit) {
        unsigned octet = bit / 8;
        Byte data = octet == 12 ? packet[23] : packet[26 + octet];
        if (data & (0x80 >> (bit % 8))) hash ^= window;
        window = (window << 1) | ((Key[(bit + 32) / 8] >> (7 - bit % 8)) & 1);
    }
    return hash;
}

[[gnu::noinline]] void process(const Job& job, Output& out) {
    out = {};
    Byte* row = out.row.data();
    row[21] = static_cast<Byte>(job.queue);
    std::copy_n(job.descriptor.data() + 16, 4, row + 27);
    unsigned declared = static_cast<unsigned>(get(job.descriptor.data() + 8, 4));
    unsigned nseg = job.descriptor[12];
    if (get(job.descriptor.data(), 8) != 0x100 ||
        get(job.descriptor.data() + 13, 3) || get(job.descriptor.data() + 20, 8) ||
        get(job.descriptor.data() + 28, 4) || declared == 0 || declared > MaxBytes ||
        nseg == 0 || nseg > 2 || job.queue > 7) {
        row[22] = 1;
        return;
    }
    std::uint64_t sum = 0;
    for (unsigned i = 0; i < nseg; ++i) {
        const Byte* sg = job.sg.data() + i * 16;
        auto addr = get(sg, 8), len = get(sg + 8, 4);
        if (addr >= job.memory.size() || len == 0 || len > job.memory.size() - addr || get(sg + 12, 4)) {
            row[22] = 2;
            return;
        }
        sum += len;
    }
    if (sum != declared) {
        row[22] = 2;
        return;
    }
    for (unsigned i = 0; i < nseg; ++i) {
        const Byte* sg = job.sg.data() + i * 16;
        unsigned len = static_cast<unsigned>(get(sg + 8, 4));
        std::copy_n(job.memory.data() + get(sg, 8), len, out.payload.data() + out.bytes);
        out.bytes += len;
    }

    std::uint32_t c32 = UINT32_MAX;
    std::uint64_t c64 = UINT64_MAX;
    const Byte* pkt = out.payload.data();
    for (unsigned i = 0; i < out.bytes; ++i) {
        c32 = (c32 >> 8) ^ Crc32[(c32 ^ pkt[i]) & 255];
        c64 = (c64 >> 8) ^ Crc64[(c64 ^ pkt[i]) & 255];
    }
    put(row, ~c32, 4);
    put(row + 4, ~c64, 8);
    put(row + 12, out.bytes, 4);
    put(row + 23, out.bytes, 4);
    if (out.bytes < 14) {
        row[20] = 1;
    } else if (pkt[12] != 8 || pkt[13] != 0) {
        row[20] = 2;
    } else if (out.bytes < 42 || pkt[14] != 0x45 || pkt[23] != 17 ||
               (unsigned(pkt[16]) * 256 + pkt[17]) != out.bytes - 14 ||
               (unsigned(pkt[38]) * 256 + pkt[39]) != out.bytes - 34) {
        row[20] = 1;
    } else {
        row[20] = 4;
        put(row + 16, hash_tuple(pkt), 4);
    }
}

std::vector<Byte> decode(const std::string& hex) {
    if (hex.size() % 2 || hex.find_first_not_of("0123456789abcdef") != std::string::npos)
        throw std::runtime_error("invalid fixture hex");
    std::vector<Byte> result;
    for (std::size_t i = 0; i < hex.size(); i += 2)
        result.push_back(static_cast<Byte>(std::stoul(hex.substr(i, 2), nullptr, 16)));
    return result;
}

long long ns(Clock::time_point a, Clock::time_point b) {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(b - a).count();
}

void validate(const Output& out, const std::vector<Byte>& row, const std::vector<Byte>& payload) {
    unsigned bytes = row[22] == 0 ? static_cast<unsigned>(payload.size()) : 0;
    if (!std::equal(row.begin(), row.end(), out.row.begin()) || out.bytes != bytes ||
        (bytes && !std::equal(payload.begin(), payload.end(), out.payload.begin())))
        throw std::runtime_error("CPU output differs from publication or expected payload");
}

// Keep boundaries observable even with the whole harness in one translation unit.
[[gnu::noinline]] void stage(std::array<Job, Batch>& work, const Job& input, unsigned count) {
    std::fill_n(work.begin(), count, input);
}
[[gnu::noinline]] void readback(std::array<Output, Batch>& host,
                               const std::array<Output, Batch>& work, unsigned count) {
    std::copy_n(work.begin(), count, host.begin());
}
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc != 4) throw std::runtime_error("usage: bench INPUT WARMUP REPETITIONS");
        std::ifstream input(argv[1]);
        const int warmup = std::stoi(argv[2]), repetitions = std::stoi(argv[3]);
        if (!input || warmup < 1 || repetitions < 1) throw std::runtime_error("invalid benchmark inputs");
        std::cout << '[';
        unsigned cases = 0;
        std::string name, packet_hex, row_hex;
        Job job;
        unsigned cookie, declared, split;
        while (input >> name >> job.queue >> cookie >> declared >> split >> packet_hex >> row_hex) {
            auto packet = decode(packet_hex), row = decode(row_hex);
            if (packet.empty() || packet.size() > MaxBytes || row.size() != 31 || split >= packet.size())
                throw std::runtime_error("unsupported packet fixture");
            job.descriptor = {};
            job.sg = {};
            job.memory = {};
            put(job.descriptor.data(), 0x100, 8);
            put(job.descriptor.data() + 8, declared, 4);
            job.descriptor[12] = split == 0 ? 1 : 2;
            put(job.descriptor.data() + 16, cookie, 4);
            unsigned first = split == 0 ? static_cast<unsigned>(packet.size()) : split;
            put(job.sg.data(), 3, 8);
            put(job.sg.data() + 8, first, 4);
            std::copy_n(packet.begin(), first, job.memory.begin() + 3);
            if (split) {
                constexpr unsigned second = MaxBytes + 13;
                put(job.sg.data() + 16, second, 8);
                put(job.sg.data() + 24, packet.size() - split, 4);
                std::copy(packet.begin() + split, packet.end(), job.memory.begin() + second);
            }
            Output initial;
            process(job, initial);
            validate(initial, row, packet);
            for (unsigned count : {1U, static_cast<unsigned>(Batch)}) {
                if (cases++) std::cout << ',';
                std::cout << "{\"id\":\"" << name << "\",\"descriptors\":" << count << ",\"samples_ns\":[";
                std::array<Job, Batch> working_input;
                std::array<Output, Batch> working_output, host_output;
                for (int i = -warmup; i < repetitions; ++i) {
                    auto start = Clock::now();
                    stage(working_input, job, count);
                    auto staged = Clock::now();
                    for (unsigned j = 0; j < count; ++j) process(working_input[j], working_output[j]);
                    auto computed = Clock::now();
                    readback(host_output, working_output, count);
                    auto end = Clock::now();
                    for (unsigned j = 0; j < count; ++j) validate(host_output[j], row, packet);
                    if (i >= 0) {
                        if (i) std::cout << ',';
                        std::cout << '[' << ns(start, staged) << ',' << ns(staged, computed) << ','
                                  << ns(computed, end) << ',' << ns(start, end) << ']';
                    }
                }
                std::cout << "]}";
            }
        }
        if (!input.eof() || cases != 8) throw std::runtime_error("incomplete matched fixture");
        std::cout << "]\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
