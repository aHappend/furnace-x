#include "baseline.h"

int main(int argc, char** argv) {
    Workload w(argc, argv);
    uint32_t t32[256];
    uint64_t t64[256];
    tables(t32, t64);
    for (int repeat = -w.warmup; repeat < w.repeats; ++repeat) {
        w.poison();
        const auto start = std::chrono::steady_clock::now();
        for (size_t k = 0; k < w.jobs.size(); ++k) {
            const Job j = w.jobs[k];
            uint32_t a = ~uint32_t(0);
            uint64_t b = ~uint64_t(0);
            for (size_t i = j.offset; i < size_t(j.offset) + j.size; ++i) {
                const uint8_t byte = w.in[i];
                w.payload[i] = byte;
                a = t32[(a ^ byte) & 255] ^ (a >> 8);
                b = t64[(b ^ byte) & 255] ^ (b >> 8);
            }
            a = ~a;
            b = ~b;
            w.actual[k] = Answer{b, a, j.enable & (uint32_t(a != j.e32) | (uint32_t(b != j.e64) << 1))};
        }
        const double elapsed = seconds(start);
        w.verify(repeat, elapsed, elapsed);
    }
}
