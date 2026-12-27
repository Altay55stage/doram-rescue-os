import Foundation
import CoreBluetooth
import Darwin

// Test source on this Mac only. Never connects, pairs, or accesses other devices.
// Line protocol on stdin: on / off / quit. Advertising always stops on EOF.
func emit(_ values: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: values, options: [.sortedKeys]),
          let line = String(data: data, encoding: .utf8) else { return }
    print(line)
    fflush(stdout)
}

final class Beacon: NSObject, CBPeripheralManagerDelegate {
    var manager: CBPeripheralManager!
    var started = false
    func begin() {
        manager = CBPeripheralManager(delegate: self, queue: .main,
            options: [CBPeripheralManagerOptionShowPowerAlertKey: false])
    }
    func peripheralManagerDidUpdateState(_ peripheral: CBPeripheralManager) {
        if peripheral.state == .poweredOn {
            if !started { started = true; emit(["event": "ready", "advertising": false]) }
        } else {
            emit(["event": "unavailable", "state": peripheral.state.rawValue])
        }
    }
    func peripheralManagerDidStartAdvertising(_ peripheral: CBPeripheralManager, error: Error?) {
        if let error = error {
            emit(["event": "error", "message": error.localizedDescription])
        } else {
            emit(["event": "on", "advertising": peripheral.isAdvertising])
        }
    }
    func confirmStopped(_ attempts: Int = 30) {
        if !manager.isAdvertising {
            emit(["event": "off", "advertising": false])
        } else if attempts > 0 {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) {
                self.confirmStopped(attempts - 1)
            }
        } else {
            emit(["event": "error", "message": "Advertising stop not confirmed within 3 seconds"])
        }
    }
    func command(_ line: String) {
        switch line {
        case "on":
            guard manager.state == .poweredOn else {
                emit(["event": "error", "message": "Bluetooth is not powered on"]); return
            }
            manager.startAdvertising([
                CBAdvertisementDataLocalNameKey: "DORAM-Test",
                CBAdvertisementDataServiceUUIDsKey: [CBUUID(string: "AC883FF8-E4E0-4F05-92ED-F77175A77329")]
            ])
        case "off":
            manager.stopAdvertising()
            confirmStopped()
        case "quit":
            manager.stopAdvertising()
            emit(["event": "stopped", "advertising": manager.isAdvertising])
            exit(0)
        default: emit(["event": "error", "message": "Unknown command"])
        }
    }
}

guard CommandLine.arguments.contains("--run-controlled-source") else {
    fputs("Explicit --run-controlled-source required to advertise on this Mac.\n", stderr)
    exit(2)
}
let beacon = Beacon()
beacon.begin()
DispatchQueue.global().async {
    while let line = readLine() {
        DispatchQueue.main.async { beacon.command(line.trimmingCharacters(in: .whitespacesAndNewlines)) }
    }
    DispatchQueue.main.async { beacon.command("quit") }
}
DispatchQueue.main.asyncAfter(deadline: .now() + 300) { beacon.command("quit") }
RunLoop.main.run()
