#include <cuda_runtime.h>

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
using Byte = std::uint8_t;
using Clock = std::chrono::steady_clock;
constexpr unsigned MaxBytes = 65;
constexpr unsigned Batch = 64;
constexpr unsigned Threads = 32;
constexpr Byte Empty = 0xa5;
constexpr char GpuUuid[] = "GPU-72785cc7-7de4-f849-e712-a03528e46823";

struct Job {
    Byte descriptor[32]{};
    Byte sg[32]{};
    Byte memory[2 * (MaxBytes + 8)]{};
    unsigned queue{};
};

struct Output {
    Byte row[31];
    Byte payload[MaxBytes];
    unsigned bytes;
};

__host__ __device__ void put(Byte* out, std::uint64_t value, unsigned bytes) {
    for (unsigned i = 0; i < bytes; ++i) out[i] = static_cast<Byte>(value >> (8 * i));
}

__device__ std::uint64_t get(const Byte* src, unsigned bytes) {
    std::uint64_t value = 0;
    for (unsigned i = 0; i < bytes; ++i) value |= std::uint64_t(src[i]) << (8 * i);
    return value;
}

template<typename Word, Word Polynomial>
struct CrcTable {
    Word entries[256]{};
    constexpr CrcTable() {
        for (unsigned b = 0; b < 256; ++b) {
            Word remainder = b;
            for (int bit = 0; bit < 8; ++bit)
                remainder = (remainder >> 1) ^ ((remainder & 1) ? Polynomial : 0);
            entries[b] = remainder;
        }
    }
};

__constant__ CrcTable<std::uint32_t, 0x82f63b78U> Crc32{};
__constant__ CrcTable<std::uint64_t, 0x9a6c9329ac4bc9b5ULL> Crc64{};
__constant__ Byte RssKey[] = {
    0x6d,0x5a,0x56,0xda,0x25,0x5b,0x0e,0xc2,0x41,0x67,0x25,0x3d,0x43,0xa3,0x8f,0xb0,
    0xd0,0xca,0x2b,0xcb,0xae,0x7b,0x30,0xb4,0x77,0xcb,0x2d,0xa3,0x80,0x30,0xf2,0x0c,
    0x6a,0x42,0xb7,0x3b,0xbe,0xac,0x01,0xfa
};

__device__ unsigned be16(const Byte* src) {
    return (unsigned(src[0]) << 8) | src[1];
}

__device__ void metadata(const Byte* pkt, unsigned bytes, Byte* row) {
    if (bytes < 14) {
        row[20] = 1;
    } else if (be16(pkt + 12) != 0x0800) {
        row[20] = 2;
    } else if (bytes < 42 || pkt[14] != 0x45 || pkt[23] != 17 ||
               be16(pkt + 16) != bytes - 14 || be16(pkt + 38) != bytes - 34) {
        row[20] = 1;
    } else {
        const Byte* addresses = pkt + 26;
        const Byte* ports = pkt + 34;
        std::uint32_t window = 0, hash = 0;
        for (unsigned i = 0; i < 4; ++i) window = (window << 8) | RssKey[i];
        for (unsigned i = 0; i < 13; ++i) {
            const Byte octet = i < 8 ? addresses[i] : (i < 12 ? ports[i - 8] : pkt[23]);
            for (int bit = 7; bit >= 0; --bit) {
                if (octet & (1U << bit)) hash ^= window;
                window = (window << 1) | ((RssKey[i + 4] >> bit) & 1U);
            }
        }
        row[20] = 4;
        put(row + 16, hash, 4);
    }
}

__device__ void process(const Job& job, Output& out) {
    Byte row[31]{};
    row[21] = static_cast<Byte>(job.queue);
    put(row + 27, get(job.descriptor + 16, 4), 4);
    const unsigned declared = static_cast<unsigned>(get(job.descriptor + 8, 4));
    const unsigned nseg = job.descriptor[12];
    unsigned copied = 0;

    if (get(job.descriptor, 8) != 0x100 || get(job.descriptor + 13, 3) ||
        get(job.descriptor + 20, 8) || get(job.descriptor + 28, 4) ||
        !declared || declared > MaxBytes || !nseg || nseg > 2 || job.queue > 7) {
        row[22] = 1;
    } else {
        std::uint64_t sum = 0;
        for (unsigned i = 0; i < nseg; ++i) {
            const Byte* sg = job.sg + 16 * i;
            const auto addr = get(sg, 8), len = get(sg + 8, 4);
            if (addr >= sizeof(job.memory) || !len || len > sizeof(job.memory) - addr || get(sg + 12, 4)) {
                row[22] = 2;
                break;
            }
            sum += len;
        }
        if (sum != declared) row[22] = 2;

        if (!row[22]) {
            Byte payload[MaxBytes];
            std::uint32_t crc32 = UINT32_MAX;
            std::uint64_t crc64 = UINT64_MAX;
            for (unsigned i = 0; i < nseg; ++i) {
                const Byte* sg = job.sg + 16 * i;
                const Byte* src = job.memory + get(sg, 8);
                const auto len = static_cast<unsigned>(get(sg + 8, 4));
                for (unsigned j = 0; j < len; ++j) {
                    const Byte octet = src[j];
                    crc32 = (crc32 >> 8) ^ Crc32.entries[(crc32 ^ octet) & 255];
                    crc64 = (crc64 >> 8) ^ Crc64.entries[(crc64 ^ octet) & 255];
                    payload[copied++] = octet;
                }
            }
            put(row, ~crc32, 4);
            put(row + 4, ~crc64, 8);
            put(row + 12, copied, 4);
            put(row + 23, copied, 4);
            metadata(payload, copied, row);
            for (unsigned i = 0; i < copied; ++i) out.payload[i] = payload[i];
        }
    }

    for (unsigned i = 0; i < sizeof(row); ++i) out.row[i] = row[i];
    out.bytes = copied;
}

__global__ void benchmark(const Job* jobs, Output* outputs, unsigned count) {
    const unsigned i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i < count) process(jobs[i], outputs[i]);
}

void check(cudaError_t status, const char* operation) {
    if (status != cudaSuccess)
        throw std::runtime_error(std::string(operation) + ": " + cudaGetErrorString(status));
}

std::string uuid_of(const cudaUUID_t& uuid) {
    std::ostringstream text;
    text << "GPU-" << std::hex << std::setfill('0');
    for (unsigned i = 0; i < sizeof(uuid.bytes); ++i) {
        if (i == 4 || i == 6 || i == 8 || i == 10) text << '-';
        text << std::setw(2) << unsigned(static_cast<Byte>(uuid.bytes[i]));
    }
    return text.str();
}

void emit_device() {
    const char* visible = std::getenv("CUDA_VISIBLE_DEVICES");
    if (!visible || !*visible) throw std::runtime_error("Runtime did not bind CUDA_VISIBLE_DEVICES");
    int count, device, runtime, driver;
    check(cudaGetDeviceCount(&count), "cudaGetDeviceCount");
    if (count != 1) throw std::runtime_error("Expected exactly one Runtime-visible GPU; found " + std::to_string(count));
    check(cudaGetDevice(&device), "cudaGetDevice");
    cudaDeviceProp prop{};
    check(cudaGetDeviceProperties(&prop, device), "cudaGetDeviceProperties");
    const auto uuid = uuid_of(prop.uuid);
    if (uuid != GpuUuid || prop.major != 7 || prop.minor != 0)
        throw std::runtime_error("Binding does not identify the admitted sm_70 GPU: " + uuid);
    check(cudaRuntimeGetVersion(&runtime), "cudaRuntimeGetVersion");
    check(cudaDriverGetVersion(&driver), "cudaDriverGetVersion");
    std::cout << "{\"gpu\":{\"name\":" << std::quoted(prop.name) << ",\"uuid\":\"" << uuid
              << "\",\"ordinal\":" << device << ",\"compute_capability\":\"" << prop.major << '.' << prop.minor
              << "\",\"cuda_runtime_version\":" << runtime << ",\"cuda_driver_api_version\":" << driver
              << "},\"threads_per_block\":" << Threads << ",\"measurements\":[";
}

std::vector<Byte> decode(const std::string& hex) {
    if (hex.size() % 2 || hex.find_first_not_of("0123456789abcdef") != std::string::npos)
        throw std::runtime_error("invalid fixture hex");
    std::vector<Byte> bytes;
    for (std::size_t i = 0; i < hex.size(); i += 2)
        bytes.push_back(static_cast<Byte>(std::stoul(hex.substr(i, 2), nullptr, 16)));
    return bytes;
}

std::string hex_of(const Byte* data, unsigned size) {
    std::ostringstream text;
    text << std::hex << std::setfill('0');
    for (unsigned i = 0; i < size; ++i) text << std::setw(2) << unsigned(data[i]);
    return text.str();
}

Job prepare(unsigned queue, unsigned cookie, unsigned declared, unsigned split, const std::vector<Byte>& packet) {
    if (packet.empty() || packet.size() > MaxBytes || split >= packet.size() || queue > 7)
        throw std::runtime_error("invalid matched packet geometry");
    Job job{};
    job.queue = queue;
    put(job.descriptor, 0x100, 8);
    put(job.descriptor + 8, declared, 4);
    job.descriptor[12] = split ? 2 : 1;
    put(job.descriptor + 16, cookie, 4);
    const unsigned first = split ? split : packet.size();
    put(job.sg, 3, 8);
    put(job.sg + 8, first, 4);
    std::copy_n(packet.begin(), first, job.memory + 3);
    if (split) {
        constexpr unsigned second = MaxBytes + 13;
        put(job.sg + 16, second, 8);
        put(job.sg + 24, packet.size() - split, 4);
        std::copy(packet.begin() + split, packet.end(), job.memory + second);
    }
    return job;
}

void validate(const Output& out, const std::vector<Byte>& row, const std::vector<Byte>& packet,
              const std::string& name, unsigned count, int trial, unsigned i) {
    const unsigned bytes = row[22] == 0 ? packet.size() : 0;
    if (out.bytes != bytes || !std::equal(row.begin(), row.end(), out.row) ||
        !std::equal(packet.begin(), packet.begin() + bytes, out.payload) ||
        !std::all_of(out.payload + bytes, out.payload + MaxBytes, [](Byte b) { return b == Empty; })) {
        throw std::runtime_error(name + " batch=" + std::to_string(count) + " trial=" + std::to_string(trial) +
            " descriptor=" + std::to_string(i) + ": wanted row=" + hex_of(row.data(), row.size()) +
            " bytes=" + std::to_string(bytes) + " payload=" + hex_of(packet.data(), bytes) +
            "; got row=" + hex_of(out.row, sizeof(out.row)) + " bytes=" + std::to_string(out.bytes) +
            " payload storage=" + hex_of(out.payload, MaxBytes));
    }
}

struct Buffers {
    Job *host_jobs = nullptr, *device_jobs = nullptr;
    Output *host_outputs = nullptr, *device_outputs = nullptr;

    void allocate() {
        check(cudaMallocHost(&host_jobs, Batch * sizeof(Job)), "cudaMallocHost jobs");
        check(cudaMalloc(&device_jobs, Batch * sizeof(Job)), "cudaMalloc jobs");
        check(cudaMallocHost(&host_outputs, Batch * sizeof(Output)), "cudaMallocHost outputs");
        check(cudaMalloc(&device_outputs, Batch * sizeof(Output)), "cudaMalloc outputs");
        std::uninitialized_default_construct_n(host_jobs, Batch);
        std::uninitialized_default_construct_n(host_outputs, Batch);
    }

    void release() {
        check(cudaFree(device_outputs), "cudaFree outputs");
        check(cudaFreeHost(host_outputs), "cudaFreeHost outputs");
        check(cudaFree(device_jobs), "cudaFree jobs");
        check(cudaFreeHost(host_jobs), "cudaFreeHost jobs");
    }
};

std::int64_t ns(Clock::time_point start, Clock::time_point end) {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(end - start).count();
}

void measure(const Buffers& buffers, const std::string& name, const Job& job,
             const std::vector<Byte>& packet, const std::vector<Byte>& row,
             unsigned count, int warmup, int repetitions) {
    std::cout << "{\"id\":" << std::quoted(name) << ",\"descriptors\":" << count << ",\"samples_ns\":[";
    unsigned compared[3]{};
    // Trial -warmup-1 is a separate correctness preflight; guard every slot against stale results.
    for (int trial = -warmup - 1; trial < repetitions; ++trial) {
        check(cudaMemset(buffers.device_outputs, Empty, count * sizeof(Output)), "cudaMemset output guards");
        check(cudaDeviceSynchronize(), "output guard synchronization");
        const auto start = Clock::now();
        std::fill_n(buffers.host_jobs, count, job);
        check(cudaMemcpy(buffers.device_jobs, buffers.host_jobs, count * sizeof(Job), cudaMemcpyHostToDevice), "H2D jobs");
        const auto staged = Clock::now();
        benchmark<<<(count + Threads - 1) / Threads, Threads>>>(buffers.device_jobs, buffers.device_outputs, count);
        check(cudaGetLastError(), "packet kernel launch");
        check(cudaDeviceSynchronize(), "packet kernel synchronization");
        const auto computed = Clock::now();
        check(cudaMemcpy(buffers.host_outputs, buffers.device_outputs, count * sizeof(Output), cudaMemcpyDeviceToHost),
              "D2H outputs");
        const auto end = Clock::now();

        const unsigned phase = trial < -warmup ? 0 : (trial < 0 ? 1 : 2);
        for (unsigned i = 0; i < count; ++i) {
            validate(buffers.host_outputs[i], row, packet, name, count, trial, i);
            ++compared[phase];
        }
        if (trial >= 0) {
            if (trial) std::cout << ',';
            std::cout << '[' << ns(start, staged) << ',' << ns(staged, computed) << ','
                      << ns(computed, end) << ',' << ns(start, end) << ']';
        }
    }
    std::cout << "],\"comparison_counts\":{\"preflight\":" << compared[0] << ",\"warmup\":" << compared[1]
              << ",\"measured\":" << compared[2] << "}}";
}
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc != 4) throw std::runtime_error("usage: bench INPUT WARMUP REPETITIONS");
        std::ifstream input(argv[1]);
        const int warmup = std::stoi(argv[2]), repetitions = std::stoi(argv[3]);
        if (!input || warmup != 8 || repetitions != 31) throw std::runtime_error("invalid benchmark inputs");
        emit_device();
        Buffers buffers;
        buffers.allocate();
        std::string name, packet_hex, row_hex;
        unsigned cases = 0;
        while (input >> name) {
            unsigned queue, cookie, declared, split;
            if (!(input >> queue >> cookie >> declared >> split >> packet_hex >> row_hex) || cases == 4)
                throw std::runtime_error("unexpected matched fixture records");
            const auto packet = decode(packet_hex), row = decode(row_hex);
            if (row.size() != sizeof(Output::row)) throw std::runtime_error("invalid expected row size");
            const Job job = prepare(queue, cookie, declared, split, packet);
            if (cases++) std::cout << ',';
            measure(buffers, name, job, packet, row, 1, warmup, repetitions);
            std::cout << ',';
            measure(buffers, name, job, packet, row, Batch, warmup, repetitions);
        }
        if (!input.eof() || cases != 4) throw std::runtime_error("incomplete matched fixture");
        buffers.release();
        std::cout << "]}\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
