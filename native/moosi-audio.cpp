// moosi-audio.exe <pid> <out.wav>
// Records ONLY the sound of one process tree (League of Legends) via WASAPI process loopback
// (Windows 10 2004+ / build 19041). Discord, Spotify, browser … are not in the recording.
// Stops when stdin is closed or "q" is written. Gaps (process silent) are filled with silence
// against the wall clock, so the sound stays in sync with the video.
// Exit codes: 0 ok, 2 usage, 3 activation failed (old Windows / no process), 4 init failed.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <audioclientactivationparams.h>
#include <wrl/implements.h>
#include <atomic>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <string>
#include <thread>
#include <vector>
#include <algorithm>

using namespace Microsoft::WRL;

static std::atomic<bool> g_stop{false};

class Handler : public RuntimeClass<RuntimeClassFlags<ClassicCom>, FtmBase, IActivateAudioInterfaceCompletionHandler> {
public:
    HANDLE done = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    HRESULT hr = E_FAIL;
    ComPtr<IAudioClient> client;
    STDMETHOD(ActivateCompleted)(IActivateAudioInterfaceAsyncOperation* op) override {
        HRESULT activateHr = E_FAIL;
        ComPtr<IUnknown> unk;
        hr = op->GetActivateResult(&activateHr, &unk);
        if (SUCCEEDED(hr)) hr = activateHr;
        if (SUCCEEDED(hr)) hr = unk.As(&client);
        SetEvent(done);
        return S_OK;
    }
};

static void write_header(FILE* f, uint32_t rate, uint16_t ch, uint32_t data_bytes) {
    uint16_t bits = 16, fmt = 1, block = ch * bits / 8;
    uint32_t byte_rate = rate * block, riff = 36 + data_bytes, sub = 16;
    fseek(f, 0, SEEK_SET);
    fwrite("RIFF", 1, 4, f); fwrite(&riff, 4, 1, f); fwrite("WAVEfmt ", 1, 8, f);
    fwrite(&sub, 4, 1, f); fwrite(&fmt, 2, 1, f); fwrite(&ch, 2, 1, f); fwrite(&rate, 4, 1, f);
    fwrite(&byte_rate, 4, 1, f); fwrite(&block, 2, 1, f); fwrite(&bits, 2, 1, f);
    fwrite("data", 1, 4, f); fwrite(&data_bytes, 4, 1, f);
}

int wmain(int argc, wchar_t** argv) {
    if (argc < 3) { fprintf(stderr, "usage: moosi-audio <pid> <out.wav>\n"); return 2; }
    DWORD pid = (DWORD)_wtoi(argv[1]);
    if (FAILED(CoInitializeEx(nullptr, COINIT_MULTITHREADED))) return 4;

    AUDIOCLIENT_ACTIVATION_PARAMS params = {};
    params.ActivationType = AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK;
    params.ProcessLoopbackParams.TargetProcessId = pid;
    params.ProcessLoopbackParams.ProcessLoopbackMode = PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE;
    PROPVARIANT pv = {};
    pv.vt = VT_BLOB;
    pv.blob.cbSize = sizeof(params);
    pv.blob.pBlobData = (BYTE*)&params;

    auto handler = Make<Handler>();
    ComPtr<IActivateAudioInterfaceAsyncOperation> op;
    HRESULT hr = ActivateAudioInterfaceAsync(VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK, __uuidof(IAudioClient), &pv,
                                             handler.Get(), &op);
    if (FAILED(hr)) { fprintf(stderr, "activate 0x%08lx\n", hr); return 3; }
    WaitForSingleObject(handler->done, 10000);
    if (FAILED(handler->hr) || !handler->client) { fprintf(stderr, "activate result 0x%08lx\n", handler->hr); return 3; }
    ComPtr<IAudioClient> client = handler->client;

    const uint32_t rate = 48000; const uint16_t ch = 2;
    WAVEFORMATEX wf = {};
    wf.wFormatTag = WAVE_FORMAT_PCM; wf.nChannels = ch; wf.nSamplesPerSec = rate; wf.wBitsPerSample = 16;
    wf.nBlockAlign = ch * 2; wf.nAvgBytesPerSec = rate * wf.nBlockAlign;
    hr = client->Initialize(AUDCLNT_SHAREMODE_SHARED,
                            AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM,
                            200000 /* 20 ms */, 0, &wf, nullptr);
    if (FAILED(hr)) { fprintf(stderr, "init 0x%08lx\n", hr); return 4; }
    HANDLE ev = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    client->SetEventHandle(ev);
    ComPtr<IAudioCaptureClient> cap;
    if (FAILED(client->GetService(IID_PPV_ARGS(&cap)))) return 4;

    FILE* f = _wfopen(argv[2], L"wb");
    if (!f) return 4;
    write_header(f, rate, ch, 0);
    uint64_t written = 0;  // frames
    std::vector<char> zeros(rate * wf.nBlockAlign / 10, 0);

    std::thread([] {   // stop on stdin EOF or 'q'
        int c;
        while ((c = getchar()) != EOF) if (c == 'q') break;
        g_stop = true;
    }).detach();

    LARGE_INTEGER freq, t0, now;
    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&t0);
    auto pad_to_clock = [&](double lag_s) {
        QueryPerformanceCounter(&now);
        double secs = double(now.QuadPart - t0.QuadPart) / double(freq.QuadPart) - lag_s;
        int64_t want = (int64_t)(secs * rate), gap = want - (int64_t)written;
        if (gap > (int64_t)rate / 10) {   // more than 100 ms missing -> silence
            while (gap > 0) {
                size_t n = (size_t)std::min<int64_t>(gap, (int64_t)(zeros.size() / wf.nBlockAlign));
                fwrite(zeros.data(), wf.nBlockAlign, n, f);
                written += n; gap -= n;
            }
        }
    };

    client->Start();
    while (!g_stop) {
        if (WaitForSingleObject(ev, 300) != WAIT_OBJECT_0) { pad_to_clock(0.3); continue; }
        UINT32 packet = 0;
        while (SUCCEEDED(cap->GetNextPacketSize(&packet)) && packet) {
            BYTE* data; UINT32 frames; DWORD flags;
            if (FAILED(cap->GetBuffer(&data, &frames, &flags, nullptr, nullptr))) break;
            pad_to_clock(double(frames) / rate);
            if (flags & AUDCLNT_BUFFERFLAGS_SILENT) {
                std::vector<char> z(frames * wf.nBlockAlign, 0);
                fwrite(z.data(), 1, z.size(), f);
            } else {
                fwrite(data, wf.nBlockAlign, frames, f);
            }
            written += frames;
            cap->ReleaseBuffer(frames);
        }
    }
    client->Stop();
    pad_to_clock(0);
    write_header(f, rate, ch, (uint32_t)(written * wf.nBlockAlign));
    fclose(f);
    return 0;
}
