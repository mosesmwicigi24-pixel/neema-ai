import XCTest

/// The flows a person drives, on the simulator against the recorded backend
/// (`-neema-canned`: `CannedBackend` in the app). The Inbox layout tests start
/// with a fixture session. The other tests use the canned sign-in form.
/// Elements are found by the accessibility labels the screens already carry
/// for VoiceOver, and the sign-in form by its identifiers.
final class NeemaUITests: XCTestCase {
    private var app: XCUIApplication!

    override func setUp() {
        continueAfterFailure = false
        app = XCUIApplication()
        app.launchArguments = ["-neema-canned"]
        if name.contains("DeepLink") { app.launchArguments += ["-neema-open", "254712345678"] }
        if name.contains("testInboxLayoutKeepsChannelsAvailable") || name.contains("testWideInboxShowsContactWorkspace") {
            app.launchArguments += ["-neema-scroll-fixture"]
        }
        app.launch()
    }

    override func tearDown() {
        app.terminate()
        app = nil
    }

    // MARK: Helpers

    /// A labeled control that can carry a count: "Inbox" also matches "Inbox, 2 new".
    private func nav(_ label: String) -> XCUIElement {
        app.buttons.matching(NSPredicate(format: "label == %@ OR label BEGINSWITH %@", label, label + ",")).firstMatch
    }

    /// Any element whose label carries the text (a row may fold its texts into one element).
    private func text(_ s: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS[c] %@", s)).firstMatch
    }

    private func signIn(password: String = "neema", file: StaticString = #filePath, line: UInt = #line) {
        let email = app.textFields["login.email"]
        XCTAssertTrue(email.waitForExistence(timeout: 15), "the sign-in form did not appear", file: file, line: line)
        type("moses@bethanyhouse.co.ke", into: email)
        type(password, into: app.secureTextFields["login.password"])
        app.buttons["login.submit"].tap()
    }

    /// Typing only once the field holds the keyboard: on a busy simulator a single tap can land
    /// before the field takes focus ("Neither element nor any descendant has keyboard focus").
    private func type(_ text: String, into field: XCUIElement) {
        let focused = NSPredicate(format: "hasKeyboardFocus == true")
        for _ in 0..<3 {
            field.tap()
            if XCTWaiter().wait(for: [XCTNSPredicateExpectation(predicate: focused, object: field)], timeout: 3) == .completed { break }
        }
        field.typeText(text)
    }

    private func signedIn(file: StaticString = #filePath, line: UInt = #line) {
        let shown = app.buttons["Open navigation menu"].waitForExistence(timeout: 20)
        // What was on screen instead, in the build log (the hierarchy as VoiceOver sees it).
        if !shown { print("neema-ui: no shell after sign-in; hierarchy:\n\(app.debugDescription)") }
        XCTAssertTrue(shown, "the shell did not appear after sign-in", file: file, line: line)
    }

    // MARK: Sign-in

    func testSignInOpensTheInbox() {
        signIn()
        signedIn()
        XCTAssertTrue(nav("All channels").isSelected)
        // The first thread of the fixtures is on the list.
        XCTAssertTrue(text("Fr. Peter Kamau").waitForExistence(timeout: 15))
        XCTAssertFalse(app.textFields["login.email"].exists)
    }

    func testWrongPasswordKeepsTheFormAndSaysSo() {
        signIn(password: "not-it")
        XCTAssertTrue(text("Invalid email or password").waitForExistence(timeout: 15))
        XCTAssertTrue(app.textFields["login.email"].exists)
        XCTAssertFalse(nav("Inbox").exists)
    }

    // MARK: Navigation

    func testInboxLayoutKeepsChannelsAvailable() {
        signedIn()
        XCTAssertTrue(text("Fr. Peter Kamau").waitForExistence(timeout: 15))
        let list = app.scrollViews["inbox.scroll"]
        let masthead = app.buttons["Open navigation menu"]
        let search = app.buttons["Search chats"]
        let bell = nav("Notifications")
        let more = app.buttons["More inbox options"]
        let whatsapp = nav("WhatsApp Business (WA)")
        let allChannels = nav("All channels")
        let me = nav("Me")
        let chats = nav("Chats")
        XCTAssertTrue(list.exists)
        XCTAssertTrue(masthead.isHittable)
        XCTAssertTrue(more.isHittable)
        XCTAssertTrue(text("live — human-held conversations").exists)
        XCTAssertTrue(search.isHittable)
        XCTAssertTrue(bell.isHittable)
        XCTAssertEqual(search.frame.midY, bell.frame.midY, accuracy: 3)
        XCTAssertGreaterThan(more.frame.midY, search.frame.midY)
        XCTAssertTrue(allChannels.isSelected)
        XCTAssertFalse(nav("Inbox").exists)
        captureInbox("Inbox layout")

        whatsapp.tap()
        XCTAssertTrue(whatsapp.isSelected)
        me.tap()
        XCTAssertTrue(me.isSelected)
        XCTAssertTrue(whatsapp.isSelected)
        chats.tap()
        allChannels.tap()

        search.tap()
        XCTAssertTrue(app.textFields["Search chats"].waitForExistence(timeout: 5))
        let keyboardTip = app.buttons["Continue"]
        if keyboardTip.waitForExistence(timeout: 2) { keyboardTip.tap() }
        XCTAssertTrue(text("Search conversations").exists)
        XCTAssertFalse(masthead.exists)
        XCTAssertFalse(bell.exists)
        captureInbox("Inbox search")
        app.buttons["inbox.close-search"].tap()

        whatsapp.tap()
        search.tap()
        let broaden = app.buttons["Search all channels"]
        XCTAssertTrue(broaden.waitForExistence(timeout: 5))
        broaden.tap()
        XCTAssertTrue(text("All channels").exists)
        app.buttons["inbox.close-search"].tap()
        XCTAssertTrue(whatsapp.isSelected)
        allChannels.tap()

        more.tap()
        app.buttons["Select"].tap()
        let cancel = app.buttons["Cancel"]
        XCTAssertTrue(cancel.waitForExistence(timeout: 5))
        cancel.tap()

        XCTAssertTrue(text("Fr. Peter Kamau").waitForExistence(timeout: 15))
        list.swipeUp(velocity: .slow)
        XCTAssertTrue(allChannels.isHittable)
        XCTAssertTrue(search.isHittable)
        XCTAssertTrue(masthead.isHittable)
        captureInbox("Inbox while scrolling")
    }

    func testWideInboxShowsContactWorkspace() throws {
        try XCTSkipUnless(app.frame.width > 700 || app.frame.height > 1000, "iPad layout test")
        XCUIDevice.shared.orientation = .landscapeLeft
        defer { XCUIDevice.shared.orientation = .portrait }
        XCTAssertTrue(text("Fr. Peter Kamau").waitForExistence(timeout: 15))
        let workspace = text("Contact workspace")
        if !workspace.exists {
            // This window can fit the list and thread but presents the workspace on demand.
            let profile = app.buttons["Fr. Peter Kamau"]
            XCTAssertTrue(profile.waitForExistence(timeout: 10))
            profile.tap()
        }
        XCTAssertTrue(workspace.waitForExistence(timeout: 10))
        let activity = nav("Activity")
        XCTAssertTrue(activity.exists)
        activity.tap()
        XCTAssertTrue(text("Activity history").waitForExistence(timeout: 10))
        captureInbox("iPad Contact workspace")
    }

    private func captureInbox(_ name: String) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    func testDrawerOpensCallsAndReturnsToInbox() {
        signIn()
        signedIn()
        app.buttons["Open navigation menu"].tap()
        let calls = nav("Calls")
        XCTAssertTrue(calls.waitForExistence(timeout: 10))
        calls.tap()
        XCTAssertTrue(nav("Inbox").waitForExistence(timeout: 10))
        nav("Inbox").tap()
        XCTAssertTrue(nav("All channels").waitForExistence(timeout: 10))
    }

    func testDrawerOpensSettings() {
        signIn()
        signedIn()
        app.buttons["Open navigation menu"].tap()
        let settings = nav("Settings")
        XCTAssertTrue(settings.waitForExistence(timeout: 10))
        settings.tap()
        let more = nav("More")
        XCTAssertTrue(more.waitForExistence(timeout: 5))
        XCTAssertTrue(more.isSelected)
    }

    func testOrdersShowsTheFixturesOrder() {
        signIn()
        signedIn()
        app.buttons["Open navigation menu"].tap()
        let orders = nav("Orders")
        XCTAssertTrue(orders.waitForExistence(timeout: 10))
        orders.tap()
        XCTAssertTrue(text("BH-1042").waitForExistence(timeout: 15))
    }

    // MARK: The thread

    func testOpeningAThreadShowsIt() {
        signIn()
        signedIn()
        let row = text("Fr. Peter Kamau")
        XCTAssertTrue(row.waitForExistence(timeout: 15))
        row.tap()
        // The full-screen thread on a phone: the header's actions and the messages.
        XCTAssertTrue(app.buttons["Call on WhatsApp"].waitForExistence(timeout: 15))
        XCTAssertTrue(text("Can you deliver to Nyeri by Friday?").waitForExistence(timeout: 15))
        let back = app.buttons["Back to inbox"]
        XCTAssertTrue(back.exists)
        back.tap()
        XCTAssertTrue(row.waitForExistence(timeout: 15))
        XCTAssertTrue(nav("All channels").isHittable)
    }

    /// A deep link that arrived signed out (`neema://?open=254712345678`, a notification tap) is kept and
    /// opens the thread right after sign-in: the path `AppModel.openConversationFor` takes on the main thread.
    func testADeepLinkOpensTheThreadAfterSignIn() {
        signIn()
        XCTAssertTrue(app.buttons["Call on WhatsApp"].waitForExistence(timeout: 20), "the deep link did not open the thread")
        XCTAssertTrue(text("Fr. Peter Kamau").waitForExistence(timeout: 10))
        XCTAssertTrue(app.buttons["Back to inbox"].exists)
    }

    // MARK: Sign-out

    func testSignOutReturnsToTheForm() {
        signIn()
        signedIn()
        app.buttons["Open navigation menu"].tap()
        let account = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Account:'")).firstMatch
        XCTAssertTrue(account.waitForExistence(timeout: 10))
        account.tap()
        let signOut = app.buttons["Sign out"]
        XCTAssertTrue(signOut.waitForExistence(timeout: 10))
        signOut.tap()
        XCTAssertTrue(app.textFields["login.email"].waitForExistence(timeout: 15))
    }
}
