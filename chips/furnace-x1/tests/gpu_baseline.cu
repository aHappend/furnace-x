#include <cuda_runtime.h>
#include "baseline.h"

static void check(cudaError_t status, const char* operation) {
    if (status != cudaSuccess) {
        std::fprintf(stderr, "%s: %s\n", operation, cudaGetErrorString(status));
        throw std::runtime_error("CUDA operation failed");
    }
}
#define CUDA(call) check((call), #call)

__constant__ uint32_t table32[256];
__constant__ uint64_t table64[256];

__global__ void packets(const Job* jobs, const uint8_t* input, uint8_t* output,
                        Answer* answers, size_t count) {
    const size_t k = blockIdx.x * blockDim.x + threadIdx.x;
    if (k >= count) return;
    const Job j = jobs[k];
    uint32_t a = ~uint32_t(0);
    uint64_t b = ~uint64_t(0);
    for (size_t i = j.offset; i < size_t(j.offset) + j.size; ++i) {
        uint8_t byte = input[i];
        output[i] = byte;
        a = table32[(a ^ byte) & 255] ^ (a >> 8);
        b = table64[(b ^ byte) & 255] ^ (b >> 8);
    }
    a = ~a;
    b = ~b;
    answers[k] = Answer{b, a, j.enable & (uint32_t(a != j.e32) | (uint32_t(b != j.e64) << 1))};
}

int main(int argc, char** argv) {
    int count, runtime, driver;
    cudaDeviceProp property{};
    CUDA(cudaGetDeviceCount(&count));
    if (count != 1) throw std::runtime_error("Expected exactly one reserved CUDA device");
    CUDA(cudaSetDevice(0));
    CUDA(cudaGetDeviceProperties(&property, 0));
    CUDA(cudaRuntimeGetVersion(&runtime));
    CUDA(cudaDriverGetVersion(&driver));
    std::printf("CUDA_DEVICE GPU-");
    for (int i = 0; i < 16; ++i) {
        if (i == 4 || i == 6 || i == 8 || i == 10) std::putchar('-');
        std::printf("%02x", static_cast<unsigned>(static_cast<unsigned char>(property.uuid.bytes[i])));
    }
    std::printf(" %d %d\n", runtime, driver);

    Workload w(argc, argv);
    uint32_t t32[256];
    uint64_t t64[256];
    tables(t32, t64);
    CUDA(cudaMemcpyToSymbol(table32, t32, sizeof(t32)));
    CUDA(cudaMemcpyToSymbol(table64, t64, sizeof(t64)));
    const size_t job_bytes = w.jobs.size() * sizeof(Job), nbytes = w.in.size(),
                 answer_bytes = w.actual.size() * sizeof(Answer);
    Job* jobs;
    uint8_t *input, *output;
    Answer* answers;
    cudaEvent_t begin, done;
    CUDA(cudaMalloc(&jobs, job_bytes));
    CUDA(cudaMalloc(&input, nbytes));
    CUDA(cudaMalloc(&output, nbytes));
    CUDA(cudaMalloc(&answers, answer_bytes));
    CUDA(cudaEventCreate(&begin));
    CUDA(cudaEventCreate(&done));
    for (int repeat = -w.warmup; repeat < w.repeats; ++repeat) {
        w.poison();
        CUDA(cudaMemcpy(output, w.payload.data(), nbytes, cudaMemcpyHostToDevice));
        CUDA(cudaMemcpy(answers, w.actual.data(), answer_bytes, cudaMemcpyHostToDevice));
        const auto start = std::chrono::steady_clock::now();
        CUDA(cudaMemcpy(jobs, w.jobs.data(), job_bytes, cudaMemcpyHostToDevice));
        CUDA(cudaMemcpy(input, w.in.data(), nbytes, cudaMemcpyHostToDevice));
        CUDA(cudaEventRecord(begin));
        packets<<<(w.jobs.size() + 127) / 128, 128>>>(jobs, input, output, answers, w.jobs.size());
        CUDA(cudaGetLastError());
        CUDA(cudaEventRecord(done));
        CUDA(cudaMemcpy(w.actual.data(), answers, answer_bytes, cudaMemcpyDeviceToHost));
        CUDA(cudaMemcpy(w.payload.data(), output, nbytes, cudaMemcpyDeviceToHost));
        const double inclusive = seconds(start);
        float milliseconds;
        CUDA(cudaEventElapsedTime(&milliseconds, begin, done));
        w.verify(repeat, milliseconds * 1e-3, inclusive);
    }
    CUDA(cudaEventDestroy(begin));
    CUDA(cudaEventDestroy(done));
    CUDA(cudaFree(jobs));
    CUDA(cudaFree(input));
    CUDA(cudaFree(output));
    CUDA(cudaFree(answers));
}
