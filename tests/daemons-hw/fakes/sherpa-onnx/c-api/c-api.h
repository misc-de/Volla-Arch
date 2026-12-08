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

/*
 * Cutting (plinius-wakeword): with fake_vad_cut set, the VAD cuts the samples itself. A sample of
 * 1.0 or more (in magnitude) is speech, anything else silence; a run of speech is an utterance once
 * silence follows (at most 8 queued, the samples its own copy). fake_vad_fails makes the VAD fail
 * to load. A Canary recognizer "recognizes" through fake_canary_text_for, if set
 * (fake_canary_decoded counts its results).
 */
static int fake_vad_cut, fake_vad_fails, fake_canary_decoded;
static float *fake_vad_run;
static int32_t fake_vad_run_n;
static long fake_vad_at;
static const char *(*fake_canary_text_for)(const float *samples, int32_t n);
static void fake_vad_cut_samples(const float *samples, int32_t n)
{
	for (int32_t i = 0; i < n; i++, fake_vad_at++) {
		if (samples[i] >= 1.0f || samples[i] <= -1.0f) {
			fake_vad_run = realloc(fake_vad_run, (fake_vad_run_n + 1) * sizeof(float));
			fake_vad_run[fake_vad_run_n++] = samples[i];
			continue;
		}
		if (fake_vad_run_n == 0)
			continue;
		if (fake_vad_n_segments < 8) {
			SherpaOnnxSpeechSegment *seg = &fake_vad_segments[fake_vad_n_segments++];
			seg->samples = fake_vad_run;
			seg->n = fake_vad_run_n;
			seg->start = (int32_t)(fake_vad_at - fake_vad_run_n);
		} else {
			free(fake_vad_run);
		}
		fake_vad_run = NULL;
		fake_vad_run_n = 0;
	}
}

static const SherpaOnnxVoiceActivityDetector *
SherpaOnnxCreateVoiceActivityDetector(const SherpaOnnxVadModelConfig *c, float buffer_s)
{
	fake_vad_min_speech = c->silero_vad.min_speech_duration;
	return fake_vad_fails ? NULL : &fake_vad;
}
static void SherpaOnnxVoiceActivityDetectorAcceptWaveform(const SherpaOnnxVoiceActivityDetector *v,
							   const float *samples, int32_t n)
{
	fake_vad_accepted += n;
	memcpy(fake_vad_last, samples, (n < 512 ? n : 512) * sizeof(float));
	if (fake_vad_cut)
		fake_vad_cut_samples(samples, n);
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
	if (fake_vad_cut)
		free((void *)fake_vad_segments[0].samples);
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
	while (fake_vad_cut && fake_vad_n_segments > 0)
		SherpaOnnxVoiceActivityDetectorPop(v);
	free(fake_vad_run);
	fake_vad_run = NULL;
	fake_vad_run_n = 0;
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
	if (s->recognizer->language[0] && fake_canary_text_for) {
		fake_canary_decoded++;
		r->text = fake_canary_text_for(s->samples, s->n);
	} else if (s->recognizer->language[0]) {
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

#endif
