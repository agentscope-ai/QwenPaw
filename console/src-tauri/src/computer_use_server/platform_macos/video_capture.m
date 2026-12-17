#import <CoreMedia/CoreMedia.h>
#import <Foundation/Foundation.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>
#import <VideoToolbox/VideoToolbox.h>
#include <stdbool.h>

typedef void (*SampleCallback)(const void *, const uint8_t *, size_t, uint64_t,
                               bool, uint32_t, uint32_t, const uint8_t *, size_t,
                               const uint8_t *, size_t);

@interface PawWindowStream : NSObject <SCStreamDelegate, SCStreamOutput> {
@public
    SCStream *stream;
    dispatch_queue_t queue;
    dispatch_source_t timer;
    VTCompressionSessionRef encoder;
    CVPixelBufferRef frame;
    SampleCallback callback;
    const void *context;
}
- (void)discardFrame;
@end

@implementation PawWindowStream
- (void)discardFrame {
    if (frame) CVPixelBufferRelease(frame);
    frame = NULL;
    if (callback) {
        VTCompressionSessionCompleteFrames(encoder, kCMTimeInvalid);
        callback(context, NULL, 0, 0, false, 0, 0, NULL, 0, NULL, 0);
    }
}

- (void)stream:(SCStream *)sender didStopWithError:(NSError *)error {
    (void)sender;
    (void)error;
    dispatch_async(queue, ^{ [self discardFrame]; });
}

- (void)stream:(SCStream *)sender didOutputSampleBuffer:(CMSampleBufferRef)sample
        ofType:(SCStreamOutputType)type {
    (void)sender;
    if (type != SCStreamOutputTypeScreen) return;
    NSArray *attachments = (__bridge NSArray *)CMSampleBufferGetSampleAttachmentsArray(sample, false);
    NSNumber *status = [attachments.firstObject objectForKey:SCStreamFrameInfoStatus];
    if (!status || status.integerValue == SCFrameStatusIdle) return;
    if (status.integerValue != SCFrameStatusComplete && status.integerValue != SCFrameStatusStarted) {
        [self discardFrame];
        return;
    }
    CVPixelBufferRef image = CMSampleBufferGetImageBuffer(sample);
    if (!image) return;
    if (frame) CVPixelBufferRelease(frame);
    frame = CVPixelBufferRetain(image);
}

- (void)dealloc {
    if (frame) CVPixelBufferRelease(frame);
    if (encoder) CFRelease(encoder);
}
@end

static void encoded(void *opaque, void *source, OSStatus status, VTEncodeInfoFlags flags,
                    CMSampleBufferRef sample) {
    (void)source;
    (void)flags;
    if (status || !sample || !CMSampleBufferDataIsReady(sample)) return;
    PawWindowStream *capture = (__bridge PawWindowStream *)opaque;
    CMFormatDescriptionRef format = CMSampleBufferGetFormatDescription(sample);
    const uint8_t *sps, *pps;
    size_t spsLength, ppsLength;
    int headerLength;
    if (CMVideoFormatDescriptionGetH264ParameterSetAtIndex(format, 0, &sps, &spsLength, NULL, &headerLength)
        || headerLength != 4
        || CMVideoFormatDescriptionGetH264ParameterSetAtIndex(format, 1, &pps, &ppsLength, NULL, NULL)) return;
    CMBlockBufferRef data = CMSampleBufferGetDataBuffer(sample);
    char *bytes;
    if (!data) return;
    size_t size = CMBlockBufferGetDataLength(data);
    if (!size) return;
    CMTime pts = CMTimeConvertScale(CMSampleBufferGetPresentationTimeStamp(sample), 1000000, kCMTimeRoundingMethod_Default);
    if (!CMTIME_IS_NUMERIC(pts) || pts.value < 0) return;
    NSArray *attachments = (__bridge NSArray *)CMSampleBufferGetSampleAttachmentsArray(sample, false);
    bool sync = ![[attachments.firstObject objectForKey:(__bridge NSString *)kCMSampleAttachmentKey_NotSync] boolValue];
    CMVideoDimensions dimensions = CMVideoFormatDescriptionGetDimensions(format);
    __attribute__((objc_precise_lifetime)) NSMutableData *contiguous = nil;
    if (!CMBlockBufferIsRangeContiguous(data, 0, size)) {
        contiguous = [NSMutableData dataWithLength:size];
        bytes = contiguous.mutableBytes;
        if (CMBlockBufferCopyDataBytes(data, 0, size, bytes)) return;
    } else if (CMBlockBufferGetDataPointer(data, 0, NULL, NULL, &bytes)) {
        return;
    }
    capture->callback(capture->context, (const uint8_t *)bytes, size,
                      (uint64_t)pts.value, sync, dimensions.width, dimensions.height,
                      sps, spsLength, pps, ppsLength);
}

void *qp_video_start(uint32_t windowID, int32_t pid, uint32_t width, uint32_t height,
                     double timeout, SampleCallback callback, const void *context) {
    @autoreleasepool {
        dispatch_time_t deadline = dispatch_time(DISPATCH_TIME_NOW, (int64_t)(timeout * NSEC_PER_SEC));
        dispatch_semaphore_t found = dispatch_semaphore_create(0);
        __block SCWindow *target;
        [SCShareableContent getShareableContentExcludingDesktopWindows:YES onScreenWindowsOnly:YES
            completionHandler:^(SCShareableContent *content, NSError *error) {
                if (!error) {
                    for (SCWindow *window in content.windows) {
                        if (window.windowID == windowID && window.owningApplication.processID == pid && window.isOnScreen) {
                            target = window;
                            break;
                        }
                    }
                }
                dispatch_semaphore_signal(found);
            }];
        if (dispatch_semaphore_wait(found, deadline) || !target) return NULL;

        PawWindowStream *capture = [PawWindowStream new];
        dispatch_queue_attr_t attr = dispatch_queue_attr_make_with_autorelease_frequency(
            DISPATCH_QUEUE_SERIAL, DISPATCH_AUTORELEASE_FREQUENCY_WORK_ITEM);
        capture->queue = dispatch_queue_create("ai.qwenpaw.window-video", attr);
        SCStreamConfiguration *config = [SCStreamConfiguration new];
        config.width = width;
        config.height = height;
        config.pixelFormat = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
        config.minimumFrameInterval = CMTimeMake(1, 15);
        config.queueDepth = 5;
        config.showsCursor = YES;
        config.ignoreShadowsSingleWindow = YES;
        config.ignoreGlobalClipSingleWindow = YES;
        config.scalesToFit = YES;
        config.preservesAspectRatio = NO;
        SCContentFilter *filter = [[SCContentFilter alloc] initWithDesktopIndependentWindow:target];
        capture->stream = [[SCStream alloc] initWithFilter:filter configuration:config delegate:capture];
        OSStatus status = VTCompressionSessionCreate(NULL, width, height, kCMVideoCodecType_H264,
            NULL, NULL, NULL, encoded, (__bridge void *)capture, &capture->encoder);
        if (status) return NULL;
        NSDictionary *settings = @{
            (__bridge NSString *)kVTCompressionPropertyKey_RealTime: @YES,
            (__bridge NSString *)kVTCompressionPropertyKey_AllowFrameReordering: @NO,
            (__bridge NSString *)kVTCompressionPropertyKey_ExpectedFrameRate: @15,
            (__bridge NSString *)kVTCompressionPropertyKey_AverageBitRate: @1200000,
            (__bridge NSString *)kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration: @1,
            (__bridge NSString *)kVTCompressionPropertyKey_ProfileLevel: (__bridge NSString *)kVTProfileLevel_H264_Baseline_AutoLevel,
        };
        if (VTSessionSetProperties(capture->encoder, (__bridge CFDictionaryRef)settings)
            || VTCompressionSessionPrepareToEncodeFrames(capture->encoder)) return NULL;
        if (![capture->stream addStreamOutput:capture type:SCStreamOutputTypeScreen
                          sampleHandlerQueue:capture->queue error:nil]) return NULL;

        dispatch_semaphore_t started = dispatch_semaphore_create(0);
        __block NSError *failure;
        SCStream *stream = capture->stream;
        [stream startCaptureWithCompletionHandler:^(NSError *error) {
            failure = error;
            dispatch_semaphore_signal(started);
        }];
        if (dispatch_semaphore_wait(started, deadline) || failure) {
            [stream removeStreamOutput:capture type:SCStreamOutputTypeScreen error:nil];
            [stream stopCaptureWithCompletionHandler:nil];
            return NULL;
        }
        dispatch_sync(capture->queue, ^{
            capture->callback = callback;
            capture->context = context;
            capture->timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, capture->queue);
            dispatch_source_set_timer(capture->timer, DISPATCH_TIME_NOW, NSEC_PER_SEC / 15, NSEC_PER_MSEC * 4);
            __weak PawWindowStream *weak = capture;
            dispatch_source_set_event_handler(capture->timer, ^{
                PawWindowStream *owner = weak;
                if (!owner || !owner->frame) return;
                // Repeat the last delivered pixel buffer while the window is
                // still. The stream sends no new image for an idle frame.
                VTCompressionSessionEncodeFrame(owner->encoder, owner->frame,
                    CMClockGetTime(CMClockGetHostTimeClock()), CMTimeMake(1, 15),
                    NULL, NULL, NULL);
            });
            dispatch_activate(capture->timer);
        });
        return (__bridge_retained void *)capture;
    }
}

void qp_video_stop(void *handle) {
    @autoreleasepool {
        PawWindowStream *capture = (__bridge_transfer PawWindowStream *)handle;
        [capture->stream removeStreamOutput:capture type:SCStreamOutputTypeScreen error:nil];
        [capture->stream stopCaptureWithCompletionHandler:nil];
        dispatch_sync(capture->queue, ^{
            dispatch_source_cancel(capture->timer);
            VTCompressionSessionCompleteFrames(capture->encoder, kCMTimeInvalid);
            VTCompressionSessionInvalidate(capture->encoder);
            capture->callback = NULL;
        });
    }
}
