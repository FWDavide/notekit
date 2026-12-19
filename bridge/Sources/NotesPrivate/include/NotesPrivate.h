// The boundary between notekit and Apple's private NotesShared framework.
//
// No IC* type crosses it: the header exposes Foundation types only, so Swift
// never holds a framework object. Every entry
// point takes NSError ** and returns nullable, so Swift imports it as throws, and
// every body runs inside one exception guard: on an NSException the unsaved
// context is rolled back, nothing is saved, and the error says so.

#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

extern NSErrorDomain const NKErrorDomain;

typedef NS_ERROR_ENUM(NKErrorDomain, NKErrorCode) {
    NKErrorFrameworkMissing = 1,
    NKErrorManifestMismatch,   // a selector is gone or its signature changed
    NKErrorStoreRefused,       // no store, or a store elsewhere
    NKErrorNoteNotFound,
    NKErrorNoteRefused,        // locked or shared
    NKErrorPreconditionFailed, // the note changed since the plan was made
    NKErrorExpectationFailed,  // a target is not where, or not as often as, the plan said
    NKErrorException,          // an NSException was caught, nothing was saved
    NKErrorSaveFailed,
    NKErrorReplicaMismatch,    // the edit would not be written as notekit's replica
};

@interface NKSession : NSObject

/// Load the frameworks and check every class and selector this helper calls,
/// with its type encoding, against the record. Never opens a store.
+ (nullable NSDictionary *)preflight:(NSError **)error;

/// nil directory means the live store, written beside a running Notes.app if
/// there is one. A directory must hold a NoteStore.sqlite,
/// and every store opened must be in it. Every write in the session is made as
/// replicaID.
- (nullable instancetype)initWithStoreDirectory:(nullable NSURL *)directory
                                      replicaID:(NSUUID *)replicaID
                                          error:(NSError **)error;

/// Length, SHA-256 of the text, and whether the note is locked, shared or
/// waiting to upload.
- (nullable NSDictionary *)describeNote:(NSString *)uuid error:(NSError **)error;

/// Finish a note after its body was written: replace each tag or note-link
/// target, a string that must occur exactly once in the note, with a tag or a
/// note-link chip, and set each listed attachment's View As size. `tags` holds
/// {"name": "#hub", "target": "QZ...ZQ"}; `links` holds {"note": the UUID of a
/// live note in the same account, "target": "QZ...ZQ"}; `sizes` holds
/// {"attachment": identifier, "size": 0 Large or 1 Small}, each an image or
/// link preview of this note. Checks the note's SHA-256, every target, every
/// linked note and every attachment before changing anything, then makes every
/// change and saves once, or saves nothing.
- (nullable NSDictionary *)finishNote:(NSString *)uuid
                                 tags:(NSArray<NSDictionary *> *)tags
                                links:(NSArray<NSDictionary *> *)links
                                sizes:(NSArray<NSDictionary *> *)sizes
                  expectingTextSHA256:(NSString *)sha
                                error:(NSError **)error;

/// Take the deletion mark off each named tag's ICHashtag record, for a tag the
/// note holds as a live inline tag. Notes marks a new tag when it saves a note
/// it loaded before notekit wrote the tag in. A tag not
/// marked is reported as already live. Refuses, saving nothing, if a name is
/// not such a tag or if anything but the tags and their cloud state would
/// change. Returns {"revived", "already", "changed"}.
- (nullable NSDictionary *)reviveTags:(NSArray<NSString *> *)names
                               ofNote:(NSString *)uuid
                                error:(NSError **)error;

/// Text edits in one save: `replace` {at, length, old, runs: [{text, link?,
/// style?}]} and `link` {at, length, url or null}, at UTF-16 offsets into the
/// text whose SHA-256 is `sha`. No operation may touch an attachment
/// character. Saved only if the result's SHA-256 is `resultSHA`.
- (nullable NSDictionary *)applyToNote:(NSString *)uuid
                            operations:(NSArray<NSDictionary *> *)ops
                   expectingTextSHA256:(NSString *)sha
                      resultTextSHA256:(NSString *)resultSHA
                                 error:(NSError **)error;

/// A new note in the folder `folderID`, made by Notes' own factory and filled
/// with `runs` ({text, link?, style}: title, body, todo or todo-done) through
/// the same edit recipe as apply, in one save, written as this session's
/// replica. Saved only if its text's SHA-256 is `resultSHA`. Refuses a
/// folder that is missing, the trash, smart, shared or being deleted.
/// Returns {"identifier", "length", "sha256", "needs_push", "replica"}.
- (nullable NSDictionary *)createNoteInFolder:(NSString *)folderID
                                         runs:(NSArray<NSDictionary *> *)runs
                             resultTextSHA256:(NSString *)resultSHA
                                        error:(NSError **)error;

@end

NS_ASSUME_NONNULL_END
