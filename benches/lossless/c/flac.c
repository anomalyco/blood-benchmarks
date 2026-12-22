#include "driver.h"
#include <inttypes.h>
#include <FLAC/stream_decoder.h>
#include <FLAC/stream_encoder.h>

typedef struct {
    Buffer in, out;
    size_t pos, capacity;
} Stream;

static uint8_t *reserve(Stream *s, size_t end) {
    CHECK(end <= 100000000);
    if (end > s->capacity) {
        size_t cap = s->capacity ? 2 * s->capacity : 4096;
        if (cap < end) cap = end;
        s->out.data = realloc(s->out.data, cap);
        CHECK(s->out.data);
        s->capacity = cap;
    }
    if (s->out.len < end) s->out.len = end;
    return s->out.data;
}

static FLAC__StreamDecoderReadStatus read_flac(const FLAC__StreamDecoder *d,
        FLAC__byte bytes[], size_t *n, void *user) {
    (void)d;
    Stream *s = user;
    if (*n > s->in.len - s->pos) *n = s->in.len - s->pos;
    if (!*n) return FLAC__STREAM_DECODER_READ_STATUS_END_OF_STREAM;
    memcpy(bytes, s->in.data + s->pos, *n);
    s->pos += *n;
    return FLAC__STREAM_DECODER_READ_STATUS_CONTINUE;
}

static FLAC__StreamDecoderWriteStatus pack_pcm(const FLAC__StreamDecoder *d,
        const FLAC__Frame *frame, const FLAC__int32 *const lanes[], void *user) {
    (void)d;
    Stream *s = user;
    unsigned depth = frame->header.bits_per_sample;
    unsigned channels = frame->header.channels;
    unsigned count = frame->header.blocksize;
    CHECK((channels == 1 || channels == 2) && (depth == 16 || depth == 24));
    size_t start = s->out.len;
    uint8_t *p = reserve(s, start + count * channels * (depth / 8)) + start;
    for (unsigned i = 0; i < count; ++i) {
        for (unsigned ch = 0; ch < channels; ++ch) {
            uint32_t x = lanes[ch][i];
            *p++ = x;
            *p++ = x >> 8;
            if (depth == 24) *p++ = x >> 16;
        }
    }
    return FLAC__STREAM_DECODER_WRITE_STATUS_CONTINUE;
}

static void fail_decode(const FLAC__StreamDecoder *d,
                        FLAC__StreamDecoderErrorStatus reason, void *user) {
    (void)d;
    (void)user;
    fprintf(stderr, "%s\n", FLAC__StreamDecoderErrorStatusString[reason]);
    exit(1);
}

static Buffer decode(Buffer in) {
    Stream s = {.in = in};
    FLAC__StreamDecoder *d = FLAC__stream_decoder_new();
    CHECK(d && FLAC__stream_decoder_set_md5_checking(d, 1));
    CHECK(FLAC__stream_decoder_init_stream(d, read_flac, NULL, NULL, NULL, NULL,
          pack_pcm, NULL, fail_decode, &s) == FLAC__STREAM_DECODER_INIT_STATUS_OK);
    CHECK(FLAC__stream_decoder_process_until_end_of_stream(d));
    CHECK(FLAC__stream_decoder_finish(d));
    FLAC__stream_decoder_delete(d);
    return s.out;
}

static FLAC__StreamEncoderWriteStatus write_flac(const FLAC__StreamEncoder *e,
        const FLAC__byte bytes[], size_t n, unsigned samples, unsigned frame, void *user) {
    (void)e;
    (void)samples;
    (void)frame;
    Stream *s = user;
    memcpy(reserve(s, s->pos + n) + s->pos, bytes, n);
    s->pos += n;
    return FLAC__STREAM_ENCODER_WRITE_STATUS_OK;
}

static FLAC__StreamEncoderSeekStatus seek_flac(const FLAC__StreamEncoder *e,
        FLAC__uint64 pos, void *user) {
    (void)e;
    Stream *s = user;
    CHECK(pos <= s->out.len);
    s->pos = pos;
    return FLAC__STREAM_ENCODER_SEEK_STATUS_OK;
}

static FLAC__StreamEncoderTellStatus tell_flac(const FLAC__StreamEncoder *e,
        FLAC__uint64 *pos, void *user) {
    (void)e;
    *pos = ((Stream *)user)->pos;
    return FLAC__STREAM_ENCODER_TELL_STATUS_OK;
}

static Buffer encode(Buffer pcm, unsigned channels, unsigned depth, unsigned rate, unsigned level) {
    Stream s = {0};
    size_t step = depth / 8;
    size_t frames = pcm.len / (channels * step);
    CHECK(frames * channels * step == pcm.len);
    // Both writers can reserve a whole uncompressed stream up front.
    reserve(&s, pcm.len + 42 + ((frames + 4095) / 4096) * 32);
    s.out.len = 0;
    FLAC__StreamEncoder *e = FLAC__stream_encoder_new();
    CHECK(e && FLAC__stream_encoder_set_channels(e, channels));
    CHECK(FLAC__stream_encoder_set_bits_per_sample(e, depth));
    CHECK(FLAC__stream_encoder_set_sample_rate(e, rate));
    CHECK(FLAC__stream_encoder_set_compression_level(e, level));
    CHECK(FLAC__stream_encoder_get_num_threads(e) == 1);
    CHECK(FLAC__stream_encoder_set_total_samples_estimate(e, frames));
    CHECK(FLAC__stream_encoder_init_stream(e, write_flac, seek_flac, tell_flac, NULL,
          &s) == FLAC__STREAM_ENCODER_INIT_STATUS_OK);
    FLAC__int32 block[4096 * 2];
    const uint8_t *p = pcm.data;
    while (frames) {
        unsigned count = frames > 4096 ? 4096 : frames;
        for (unsigned i = 0; i < count * channels; ++i) {
            int32_t lo = p[0] | (p[1] << 8);
            if (step == 3) lo |= p[2] << 16;
            int32_t sign = 1 << (depth - 1);
            block[i] = (lo ^ sign) - sign;
            p += step;
        }
        CHECK(FLAC__stream_encoder_process_interleaved(e, block, count));
        frames -= count;
    }
    CHECK(FLAC__stream_encoder_finish(e));
    FLAC__stream_encoder_delete(e);
    return s.out;
}

int main(int argc, char **argv) {
    CHECK(argc >= 4);
    int enc = !strcmp(argv[1], "flac-encode");
    CHECK(enc ? argc == 8 : (argc == 4 && !strcmp(argv[1], "flac-decode")));
    CHECK(!enc || !strcmp(argv[7], "5") || !strcmp(argv[7], "0") || !strcmp(argv[7], "8"));
    unsigned level = enc ? argv[7][0] - '0' : 0;
    unsigned channels = enc ? number(argv[4]) : 1;
    unsigned depth = enc ? number(argv[5]) : 16;
    unsigned rate = enc ? number(argv[6]) : 48000;
    CHECK((channels == 1 || channels == 2) && (depth == 16 || depth == 24));
    Buffer in = read_file(argv[2], 0);
    uint64_t start = now_ns();
    Buffer out = enc ? encode(in, channels, depth, rate, level) : decode(in);
    uint64_t elapsed = now_ns() - start;
    write_file(argv[3], out);
    printf("%" PRIu64 "\n", elapsed);
    free(in.data);
    free(out.data);
    return 0;
}
