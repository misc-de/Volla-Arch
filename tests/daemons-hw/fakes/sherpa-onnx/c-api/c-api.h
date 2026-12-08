/*
 * Host stand-in for the parts of sherpa-onnx's C API that plinius-dictated and plinius-wakeword use
 * (tests/daemons-hw). No model is loaded: the voice activity detector reports what the test
 * sets in fake_vad_speech and hands out the segments in fake_vad_segments; the recognizer
 * "recognizes" an utterance as fake_text_for(samples, n). A recognizer made with a Canary
 * config "recognizes" it as fake_canary_text (its language and the number of samples, with
 * punctuation as Canary writes it), or fails to load when fake_canary_fails is set. The
 * decoding method and hotword score of the last Parakeet config are kept, the hotwords of the
 * last stream made with them too (fake_stream_hotwords, fake_hotword_streams), the VAD's
 * min_speech_duration in fake_vad_min_speech.
 */
#ifndef FAKE_SHERPA_ONNX_C_API_H
#define FAKE_SHERPA_ONNX_C_API_H

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
	const float *samples;
	int32_t n;
	int32_t start;
} SherpaOnnxSpeechSegment;

typedef struct {
	int unused;
} SherpaOnnxVoiceActivityDetector;
typedef struct {
	char language[8];          /* "" for Parakeet */
} SherpaOnnxOfflineRecognizer;
typedef struct {
	const SherpaOnnxOfflineRecognizer *recognizer;
	const float *samples;
	int32_t n;
} SherpaOnnxOfflineStream;
typedef struct {
	const char *text;
} SherpaOnnxOfflineRecognizerResult;

typedef struct {
	const char *model;
	float threshold, min_silence_duration, min_speech_duration;
	int32_t window_size;
	float max_speech_duration;
} SherpaOnnxSileroVadModelConfig;

typedef struct {
	SherpaOnnxSileroVadModelConfig silero_vad;
	int32_t sample_rate, num_threads;
	const char *provider;
	int32_t debug;
} SherpaOnnxVadModelConfig;

typedef struct {
	int32_t sample_rate, feature_dim;
} SherpaOnnxFeatureConfig;

typedef struct {
	const char *encoder, *decoder, *joiner;
} SherpaOnnxOfflineTransducerModelConfig;

typedef struct {
	const char *encoder, *decoder, *src_lang, *tgt_lang;
	int32_t use_pnc;
} SherpaOnnxOfflineCanaryModelConfig;

typedef struct {
	SherpaOnnxOfflineTransducerModelConfig transducer;
	SherpaOnnxOfflineCanaryModelConfig canary;
	const char *tokens;
	int32_t num_threads;
	int32_t debug;
	const char *provider, *model_type;
} SherpaOnnxOfflineModelConfig;

typedef struct {
	SherpaOnnxFeatureConfig feat_config;
	SherpaOnnxOfflineModelConfig model_config;
	const char *decoding_method;
	int32_t max_active_paths;
	const char *hotwords_file;
	float hotwords_score;
} SherpaOnnxOfflineRecognizerConfig;

static SherpaOnnxVoiceActivityDetector fake_vad;
static SherpaOnnxOfflineRecognizer fake_recognizer;
static int fake_vad_speech;          /* what Detected() answers */
static long fake_vad_accepted;       /* samples handed to the VAD */
static float fake_vad_last[512];     /* the last window */
static SherpaOnnxSpeechSegment fake_vad_segments[8];
static int fake_vad_n_segments;
static const char *fake_text_for(const float *samples, int32_t n);
static int fake_canary_fails;      /* a Canary config does not load */
static int fake_canary_loads;      /* Canary recognizers made */
static int fake_canary_freed;      /* ... and destroyed */
static const char *fake_canary_text = " %s with %d samples ? ? ";
static char fake_decoding_method[32];
static int fake_max_active_paths;
static float fake_hotwords_score, fake_vad_min_speech;
static char fake_stream_hotwords[2048];
static int fake_hotword_streams;

static const SherpaOnnxVoiceActivityDetector *
SherpaOnnxCreateVoiceActivityDetector(const SherpaOnnxVadModelConfig *c, float buffer_s)
{
	fake_vad_min_speech = c->silero_vad.min_speech_duration;
	return &fake_vad;
}
static void SherpaOnnxVoiceActivityDetectorAcceptWaveform(const SherpaOnnxVoiceActivityDetector *v,
							   const float *samples, int32_t n)
{
	fake_vad_accepted += n;
	memcpy(fake_vad_last, samples, (n < 512 ? n : 512) * sizeof(float));
}
static int32_t SherpaOnnxVoiceActivityDetectorDetected(const SherpaOnnxVoiceActivityDetector *v)
{
	return fake_vad_speech;
}
static int32_t SherpaOnnxVoiceActivityDetectorEmpty(const SherpaOnnxVoiceActivityDetector *v)
{
	return fake_vad_n_segments == 0;
}
static const SherpaOnnxSpeechSegment *SherpaOnnxVoiceActivityDetectorFront(const SherpaOnnxVoiceActivityDetector *v)
{
	SherpaOnnxSpeechSegment *s = malloc(sizeof *s);
	*s = fake_vad_segments[0];
	return s;
}
static void SherpaOnnxVoiceActivityDetectorPop(const SherpaOnnxVoiceActivityDetector *v)
{
	memmove(fake_vad_segments, fake_vad_segments + 1, sizeof fake_vad_segments - sizeof fake_vad_segments[0]);
	fake_vad_n_segments--;
}
static int fake_vad_flushed, fake_vad_reset;
static void SherpaOnnxVoiceActivityDetectorFlush(const SherpaOnnxVoiceActivityDetector *v)
{
	fake_vad_flushed++;
}
static void SherpaOnnxVoiceActivityDetectorReset(const SherpaOnnxVoiceActivityDetector *v)
{
	fake_vad_reset++;
}
static void SherpaOnnxDestroySpeechSegment(const SherpaOnnxSpeechSegment *s)
{
	free((void *)s);
}

static const SherpaOnnxOfflineRecognizer *SherpaOnnxCreateOfflineRecognizer(const SherpaOnnxOfflineRecognizerConfig *c)
{
	SherpaOnnxOfflineRecognizer *r;

	if (c->model_config.canary.encoder == NULL) {
		snprintf(fake_decoding_method, sizeof fake_decoding_method, "%s", c->decoding_method);
		fake_max_active_paths = c->max_active_paths;
		fake_hotwords_score = c->hotwords_score;
		return &fake_recognizer;
	}
	if (fake_canary_fails)
		return NULL;
	r = calloc(1, sizeof *r);
	snprintf(r->language, sizeof r->language, "%s", c->model_config.canary.src_lang);
	fake_canary_loads++;
	return r;
}
static void SherpaOnnxDestroyOfflineRecognizer(const SherpaOnnxOfflineRecognizer *r)
{
	if (r != &fake_recognizer) {
		fake_canary_freed++;
		free((void *)r);
	}
}
static const SherpaOnnxOfflineStream *SherpaOnnxCreateOfflineStream(const SherpaOnnxOfflineRecognizer *r)
{
	SherpaOnnxOfflineStream *s = calloc(1, sizeof(SherpaOnnxOfflineStream));
	s->recognizer = r;
	return s;
}
static const SherpaOnnxOfflineStream *SherpaOnnxCreateOfflineStreamWithHotwords(const SherpaOnnxOfflineRecognizer *r,
										const char *hotwords)
{
	snprintf(fake_stream_hotwords, sizeof fake_stream_hotwords, "%s", hotwords);
	fake_hotword_streams++;
	return SherpaOnnxCreateOfflineStream(r);
}
static void SherpaOnnxAcceptWaveformOffline(const SherpaOnnxOfflineStream *s, int32_t rate, const float *samples,
					    int32_t n)
{
	((SherpaOnnxOfflineStream *)s)->samples = samples;
	((SherpaOnnxOfflineStream *)s)->n = n;
}
static void SherpaOnnxDecodeOfflineStream(const SherpaOnnxOfflineRecognizer *r, const SherpaOnnxOfflineStream *s) {}
static const SherpaOnnxOfflineRecognizerResult *SherpaOnnxGetOfflineStreamResult(const SherpaOnnxOfflineStream *s)
{
	static __thread char buf[96];
	SherpaOnnxOfflineRecognizerResult *r = malloc(sizeof *r);
	if (s->recognizer->language[0]) {
		snprintf(buf, sizeof buf, fake_canary_text, s->recognizer->language, (int)s->n);
		r->text = buf;
	} else {
		r->text = fake_text_for(s->samples, s->n);
	}
	return r;
}
static void SherpaOnnxDestroyOfflineRecognizerResult(const SherpaOnnxOfflineRecognizerResult *r)
{
	free((void *)r);
}
static void SherpaOnnxDestroyOfflineStream(const SherpaOnnxOfflineStream *s)
{
	free((void *)s);
}

/*
 * Keyword spotting (plinius-wakeword). No model: the stream collects samples, is ready for each
 * FAKE_KWS_CHUNK of them, and a chunk holding the sample value FAKE_KWS_WORD (7.0) is the word
 * heard. fake_kws_fails makes the spotter fail to load. The spotter keeps its keywords: the file's
 * name, or "buf:" and the keywords given in memory (fake_spotter.keywords).
 */
#define FAKE_KWS_CHUNK 1600
#define FAKE_KWS_WORD 7.0f
typedef struct {
	const char *encoder, *decoder, *joiner;
} SherpaOnnxOnlineTransducerModelConfig;
typedef struct {
	SherpaOnnxOnlineTransducerModelConfig transducer;
	const char *tokens;
	int32_t num_threads;
	const char *provider;
	int32_t debug;
} SherpaOnnxOnlineModelConfig;
typedef struct {
	SherpaOnnxFeatureConfig feat_config;
	SherpaOnnxOnlineModelConfig model_config;
	int32_t max_active_paths;
	int32_t num_trailing_blanks;
	float keywords_score;
	float keywords_threshold;
	const char *keywords_file;
	const char *keywords_buf;
	int32_t keywords_buf_size;
} SherpaOnnxKeywordSpotterConfig;
typedef struct {
	char keywords[512];
} SherpaOnnxKeywordSpotter;
typedef struct {
	long pending;            /* samples not yet decoded */
	int word;                /* a pending sample was FAKE_KWS_WORD */
	int heard;               /* the last decoded chunk held it */
} SherpaOnnxOnlineStream;
typedef struct {
	const char *keyword;
} SherpaOnnxKeywordResult;
static SherpaOnnxKeywordSpotter fake_spotter;
static int fake_kws_fails, fake_kws_loads, fake_kws_streams, fake_kws_resets, fake_kws_spotters;
static long fake_kws_accepted;
static const SherpaOnnxKeywordSpotter *SherpaOnnxCreateKeywordSpotter(const SherpaOnnxKeywordSpotterConfig *c)
{
	if (fake_kws_fails)
		return NULL;
	// as keyword-spotter.cc Validate(): a keywords_buf and a keywords_file at the same time fail
	if (c->keywords_buf && c->keywords_buf[0] && c->keywords_file && c->keywords_file[0])
		return NULL;
	if (c->keywords_buf)
		snprintf(fake_spotter.keywords, sizeof fake_spotter.keywords, "buf:%.*s", (int)c->keywords_buf_size,
			 c->keywords_buf);
	else
		snprintf(fake_spotter.keywords, sizeof fake_spotter.keywords, "%s", c->keywords_file);
	fake_kws_loads++;
	fake_kws_spotters++;
	return &fake_spotter;
}
static void SherpaOnnxDestroyKeywordSpotter(const SherpaOnnxKeywordSpotter *k)
{
	fake_kws_spotters--;
}
static const SherpaOnnxOnlineStream *SherpaOnnxCreateKeywordStream(const SherpaOnnxKeywordSpotter *k)
{
	fake_kws_streams++;
	return calloc(1, sizeof(SherpaOnnxOnlineStream));
}
static void SherpaOnnxDestroyOnlineStream(const SherpaOnnxOnlineStream *s)
{
	fake_kws_streams--;
	free((void *)s);
}
static void SherpaOnnxOnlineStreamAcceptWaveform(const SherpaOnnxOnlineStream *cs, int32_t rate, const float *samples,
						 int32_t n)
{
	SherpaOnnxOnlineStream *s = (SherpaOnnxOnlineStream *)cs;
	for (int32_t i = 0; i < n; i++)
		s->word |= samples[i] == FAKE_KWS_WORD;
	s->pending += n;
	fake_kws_accepted += n;
}
static int32_t SherpaOnnxIsKeywordStreamReady(const SherpaOnnxKeywordSpotter *k, const SherpaOnnxOnlineStream *s)
{
	return s->pending >= FAKE_KWS_CHUNK;
}
static void SherpaOnnxDecodeKeywordStream(const SherpaOnnxKeywordSpotter *k, const SherpaOnnxOnlineStream *cs)
{
	SherpaOnnxOnlineStream *s = (SherpaOnnxOnlineStream *)cs;
	s->pending -= FAKE_KWS_CHUNK;
	s->heard = s->word;
	s->word = 0;
}
static const SherpaOnnxKeywordResult *SherpaOnnxGetKeywordResult(const SherpaOnnxKeywordSpotter *k,
								  const SherpaOnnxOnlineStream *s)
{
	SherpaOnnxKeywordResult *r = calloc(1, sizeof *r);
	r->keyword = s->heard ? "HEY PLINIUS" : "";
	return r;
}
static void SherpaOnnxDestroyKeywordResult(const SherpaOnnxKeywordResult *r)
{
	free((void *)r);
}
static void SherpaOnnxResetKeywordStream(const SherpaOnnxKeywordSpotter *k, const SherpaOnnxOnlineStream *cs)
{
	SherpaOnnxOnlineStream *s = (SherpaOnnxOnlineStream *)cs;
	s->pending = s->word = s->heard = 0;
	fake_kws_resets++;
}

#endif
