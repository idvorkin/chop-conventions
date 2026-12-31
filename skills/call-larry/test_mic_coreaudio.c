// The sound system for test_mic.py. mic.swift is linked with these functions in place of CoreAudio's, so a test
// neither sees nor changes the devices of the Mac it runs on.
//
// $MIC_DEVICES names a file with one input per line, `uid|name|transport|`, with a `*` at the end of the one in use.
// A line of the same form on stdin plugs that input in, once mic is listening for devices.
#include <CoreAudio/CoreAudio.h>
#include <dispatch/dispatch.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

enum { kMost = 8, kFirstID = 100 };
typedef struct {
    char uid[128], name[128], transport[5], used[2];
} Input;

static FILE* devices(const char* mode)
{
    FILE* file = fopen(getenv("MIC_DEVICES"), mode);
    if (file == NULL) abort();
    return file;
}

static UInt32 load(Input inputs[kMost])
{
    FILE* file = devices("r");
    char line[512];
    UInt32 count = 0;
    while (count < kMost && fgets(line, sizeof line, file)) {
        Input* i = &inputs[count++];
        *i = (Input){0};
        if (sscanf(line, "%127[^|]|%127[^|]|%4[^|]|%1[*]", i->uid, i->name, i->transport, i->used) < 3) abort();
    }
    fclose(file);
    return count;
}

static UInt32 code(const char* c) { return (UInt32)c[0] << 24 | (UInt32)c[1] << 16 | (UInt32)c[2] << 8 | (UInt32)c[3]; }

OSStatus AudioObjectGetPropertyDataSize(
    AudioObjectID object, const AudioObjectPropertyAddress* address, UInt32 qualifierSize, const void* qualifier,
    UInt32* size)
{
    Input inputs[kMost];
    const UInt32 count = load(inputs);
    switch (address->mSelector) {
        case kAudioHardwarePropertyDevices: *size = count * sizeof(AudioObjectID); return noErr;
        case kAudioHardwarePropertyDefaultInputDevice:
        case kAudioDevicePropertyStreams: *size = sizeof(AudioObjectID); return noErr;
        default: return kAudioHardwareUnknownPropertyError;
    }
}

OSStatus AudioObjectGetPropertyData(
    AudioObjectID object, const AudioObjectPropertyAddress* address, UInt32 qualifierSize, const void* qualifier,
    UInt32* size, void* data)
{
    Input inputs[kMost];
    const UInt32 count = load(inputs);
    if (object == kAudioObjectSystemObject) {
        for (UInt32 i = 0; i < count; i++) {
            const AudioObjectID id = kFirstID + i;
            if (address->mSelector == kAudioHardwarePropertyDevices) ((AudioObjectID*)data)[i] = id;
            else if (inputs[i].used[0]) *(AudioObjectID*)data = id;
        }
        return noErr;
    }
    const Input* input = &inputs[object - kFirstID];
    switch (address->mSelector) {
        case kAudioDevicePropertyStreams: *(AudioObjectID*)data = object + kMost; return noErr;
        case kAudioDevicePropertyTransportType: *(UInt32*)data = code(input->transport); return noErr;
        case kAudioObjectPropertyName:
        case kAudioDevicePropertyDeviceUID:
            *(CFStringRef*)data = CFStringCreateWithCString(
                NULL, address->mSelector == kAudioObjectPropertyName ? input->name : input->uid, kCFStringEncodingUTF8);
            return noErr;
        default: return kAudioHardwareUnknownPropertyError;
    }
}

OSStatus AudioObjectSetPropertyData(
    AudioObjectID object, const AudioObjectPropertyAddress* address, UInt32 qualifierSize, const void* qualifier,
    UInt32 size, const void* data)
{
    if (address->mSelector != kAudioHardwarePropertyDefaultInputDevice) return kAudioHardwareUnknownPropertyError;
    Input inputs[kMost];
    const UInt32 count = load(inputs);
    FILE* file = devices("w");
    for (UInt32 i = 0; i < count; i++) {
        const char* used = kFirstID + i == *(const AudioObjectID*)data ? "*" : "";
        fprintf(file, "%s|%s|%s|%s\n", inputs[i].uid, inputs[i].name, inputs[i].transport, used);
    }
    fclose(file);
    return noErr;
}

OSStatus AudioObjectAddPropertyListenerBlock(
    AudioObjectID object, const AudioObjectPropertyAddress* address, dispatch_queue_t queue,
    AudioObjectPropertyListenerBlock changed)
{
    static dispatch_source_t plugs;
    const AudioObjectPropertyAddress what = *address;
    plugs = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, STDIN_FILENO, 0, queue);
    dispatch_source_set_event_handler(plugs, ^{
        char line[512];
        const ssize_t length = read(STDIN_FILENO, line, sizeof line);
        // The test is over, or was killed: `mic watch` never ends by itself.
        if (length <= 0) exit(0);
        FILE* file = devices("a");
        fwrite(line, 1, (size_t)length, file);
        fclose(file);
        changed(1, &what);
    });
    dispatch_resume(plugs);
    return noErr;
}
