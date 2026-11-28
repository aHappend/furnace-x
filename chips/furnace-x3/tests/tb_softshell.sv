`timescale 1ns/1ps
module tb_softshell;
    import ShellTypes::*;
    logic clk = 0, dclk = 0, pclk = 0;
    always #5 clk = !clk;
    always #7 dclk = !dclk;
    initial begin #2; forever #3 pclk = !pclk; end
    logic rst = 1, drst = 1, prst = 1;
    logic reg_read = 0, reg_write = 0;
    logic [17:0] reg_addr = 0;
    logic [63:0] reg_wdata = 0;
    wire [63:0] reg_rdata;
    wire reg_rvalid;
    wire [31:0] id, version, status_pin;
    logic dready = 0, drvalid = 0;
    wire dread, dwrite;
    wire [AVL_ADDR_WIDTH-1:0] daddr;
    wire [AVL_DATA_WIDTH-1:0] dwdata;
    logic [AVL_DATA_WIDTH-1:0] drdata = 0;
    wire [AVL_SIZE-1:0] dburst;
    wire [AVL_BE_WIDTH-1:0] dbe;
    wire preq, pwreq, pafull;
    logic pack_rd = 0, prwen = 0, pack_wr = 0, pwren = 0, pwdone = 0;
    wire [25:0] prbytes, pwbytes;
    wire [63:0] praddr, pwaddr;
    wire [255:0] pwdata;
    logic [255:0] prdata = 0;

    SoftShell dut (
        .pcie_refclk(pclk), .pcie_pinrst_n(!prst), .nic_refclk(1'b0), .tor_refclk(1'b0),
        .clk_100(clk), .rst_100(rst),
        .role_id_out(id), .role_version_out(version), .role_status_out(status_pin),
        .aslregA_read_in(reg_read), .aslregA_write_in(reg_write), .aslregA_addr_in(reg_addr),
        .aslregA_wrdata_in(reg_wdata), .aslregA_rddata_out(reg_rdata), .aslregA_rdvalid_out(reg_rvalid),
        .aslregB_read_in(1'b0), .aslregB_write_in(1'b0), .aslregB_addr_in('0), .aslregB_wrdata_in('0),
        .shellreg_rddata_in('0), .shellreg_rdvalid_in(1'b0), .asl_network_active_in(1'b0),
        .nic_clk(clk), .nic_rst(rst), .tor_clk(clk), .tor_rst(rst), .nic_rx_in('0), .tor_rx_in('0),
        .nic_rx_valid_in(1'b0), .nic_rx_error_in(1'b0), .nic_rx_fcs_error_in(1'b0), .nic_rx_fcs_valid_in(1'b0),
        .tor_rx_valid_in(1'b0), .tor_rx_error_in(1'b0), .tor_rx_fcs_error_in(1'b0), .tor_rx_fcs_valid_in(1'b0),
        .nic_tx_ready_in(1'b1), .tor_tx_ready_in(1'b1),
        .ammA_clk(dclk), .ammA_rst(drst), .ammA_ready_in(dready),
        .ammA_read_out(dread), .ammA_write_out(dwrite), .ammA_address_out(daddr),
        .ammA_readdata_in(drdata), .ammA_writedata_out(dwdata), .ammA_burstcount_out(dburst),
        .ammA_byteenable_out(dbe), .ammA_readdatavalid_in(drvalid),
        .ammB_clk(dclk), .ammB_rst(drst), .ammB_ready_in(1'b0), .ammB_readdata_in('0), .ammB_readdatavalid_in(1'b0),
        .pcieA_clk(pclk), .pcieA_rst(prst), .pcieB_clk(pclk), .pcieB_rst(prst),
        .pcieA_intack_in(1'b0), .pcieB_intack_in(1'b0), .pcieA_intmax_in('0), .pcieB_intmax_in('0),
        .pcieA_intaux_read_in(1'b0), .pcieB_intaux_read_in(1'b0),
        .pcieA_wrreq_out(pwreq), .pcieA_wrack_in(pack_wr), .pcieA_wrbytes_out(pwbytes),
        .pcieA_wraddr_out(pwaddr), .pcieA_wrdata_out(pwdata), .pcieA_wrdata_rden_in(pwren), .pcieA_wrdone_in(pwdone),
        .pcieA_rdreq_out(preq), .pcieA_rdack_in(pack_rd), .pcieA_rdbytes_out(prbytes),
        .pcieA_rdaddr_out(praddr), .pcieA_rddata_in(prdata), .pcieA_rddata_wren_in(prwen), .pcieA_rddata_afull_out(pafull),
        .pcieB_wrack_in(1'b0), .pcieB_wrdata_rden_in(1'b0), .pcieB_wrdone_in(1'b0),
        .pcieB_rdack_in(1'b0), .pcieB_rddata_in('0), .pcieB_rddata_wren_in(1'b0)
    );

    localparam int STORAGE = 'h10000;
    localparam int RING = 'h2000, SG = 'h3000, PAY0 = 'h3fe3, PAY1 = 'h538d;
    byte unsigned dmem[STORAGE], pmem[STORAGE], transfer[1024], stimulus[1024];
    int role_cycles, dc, pc, dreads, dwrites, preads, pwrites, crossings;
    int pc_results, rx_before_result, result_before_rx, abort_results;
    int pci_payload_reads, case_marker;
    int payload_pos, payload_packets, observed_ring_reads;
    int expected_payload_bytes, expected_ring_reads;
    bit expect_payload = 0;
    bit inject_fault = 0, fault_injected = 0;
    bit check_stale_ddr_response;

    task automatic require(input bit ok, input string what);
        if (!ok) $fatal(1, "CHECK:%s role_cycle=%0d case=%0d", what, role_cycles, case_marker);
    endtask

    bit got_result, got_rx, pci_read_owned;
    always @(posedge clk) begin
        role_cycles++;
        if (!rst && check_stale_ddr_response)
            require(!dut.role.ddr_response, "DDR_STALE_READ_RESPONSE");
        if (rst || dut.role_abort) begin
            pci_read_owned = 0;
            got_result = 0;
            got_rx = 0;
        end else begin
            if (dut.cmd_valid && dut.cmd_ready && !dut.cmd_write) begin
                require(!pci_read_owned, "PCIE_READ_OVERLAP");
                pci_read_owned = 1;
                got_result = 0;
                got_rx = 0;
            end
            if (dut.cpl_valid && dut.cpl_ready) begin
                pc_results++;
                if (pci_read_owned) begin
                    require(!got_result && !dut.cpl_error, "PCIE_COMPLETION_IDENTITY");
                    got_result = 1;
                    if (!got_rx) result_before_rx++;
                end
            end
            if (dut.rx_valid && dut.rx_ready && dut.rx_last) begin
                require(pci_read_owned && !got_rx, "PCIE_RX_TERMINAL_OWNERSHIP");
                got_rx = 1;
                if (!got_result) rx_before_result++;
            end
            if (got_rx && got_result) begin
                got_rx = 0; got_result = 0; pci_read_owned = 0;
            end
        end
        if (!rst && dut.role_abort && dut.cpl_valid) begin
            require(dut.cpl_ready && dut.cpl_error, "ABORT_COMPLETION_DRAIN");
            abort_results++;
        end
        if (expect_payload && dut.role.packet_engine.m_axis_tvalid) begin
            require(expected_payload_bytes > 0, "SHELL_DESCRIPTOR_ERROR_EMITTED_PAYLOAD");
            for (int i=0; i<64; i++) begin
                require(dut.role.packet_engine.m_axis_tkeep[i] == (payload_pos < expected_payload_bytes),
                        "SHELL_PAYLOAD_KEEP");
                if (dut.role.packet_engine.m_axis_tkeep[i]) begin
                    require(dut.role.packet_engine.m_axis_tdata[8*i+:8] == stimulus[payload_pos],
                            "SHELL_PAYLOAD_BYTE");
                    payload_pos++;
                end
            end
            require(dut.role.packet_engine.m_axis_tlast == (payload_pos == expected_payload_bytes),
                    "SHELL_PAYLOAD_TERMINAL");
            if (dut.role.packet_engine.m_axis_tlast) begin
                payload_packets++;
                payload_pos = 0;
            end
        end
    end

    int read_due = -1;
    int immediate_reads, stalled_reads, stalled_writes;
    bit stalled_ddr, force_waitrequest, immediate_read, defer_read_valid;
    logic [AVL_DATA_WIDTH-1:0] read_beat;
    logic [AVL_ADDR_WIDTH+AVL_SIZE+AVL_BE_WIDTH+AVL_DATA_WIDTH+1:0] avalon_stalled;
    always @(posedge dclk) begin
        dc++;
        if (drst) begin
            read_due = -1;
            stalled_ddr = 0;
        end else begin
            if (stalled_ddr) require(avalon_stalled == {dread,dwrite,daddr,dburst,dbe,dwdata}, "DDR_WAITREQUEST_HOLD");
            stalled_ddr = (dread || dwrite) && !dready;
            avalon_stalled = {dread,dwrite,daddr,dburst,dbe,dwdata};
            if (dread && !dready) stalled_reads++;
            if (dwrite && !dready) stalled_writes++;
            if ((dread || dwrite) && dready) begin
                require(dread != dwrite && dburst == 1 && daddr < AVL_ADDR_WIDTH'(STORAGE/64), "DDR_COMMAND_GEOMETRY");
                if (dread) begin
                    if (read_due >= 0 || dbe != AVL_BE_WIDTH'(64'hffff_ffff_ffff_ffff))
                        $fatal(1,"CHECK:DDR_SINGLE_READ dclk=%0d pending_due=%0d address=%h enable=%h valid=%b",
                               dc,read_due,daddr,dbe,drvalid);
                    if (drvalid) immediate_reads++;
                    else begin
                        read_due = dc + 3 + dc%7;
                        for (int i = 0; i < 64; i++) read_beat[8*i+:8] = dmem[int'(daddr)*64+i];
                    end
                    dreads++;
                    if (expected_ring_reads != 0 && int'(daddr)*64 >= RING &&
                        int'(daddr)*64 < RING+expected_ring_reads*32) begin
                        require(int'(daddr)*64 == RING+(observed_ring_reads/2)*64,"SHELL_BATCH_RING_ORDER");
                        observed_ring_reads++;
                    end
                end else begin
                    dwrites++;
                    for (int i = 0; i < 64; i++) if (dbe[i]) dmem[int'(daddr)*64+i] = dwdata[8*i+:8];
                end
            end
            if (drvalid) read_due = -1;
        end
    end
    always @(negedge dclk) begin
        dready = !drst && !force_waitrequest && dc%9 >= 4;
        drvalid = !drst && !defer_read_valid && read_due >= 0 && read_due <= dc+1;
        drdata = drvalid ? read_beat : {16{32'h5a00_0000 ^ 32'(dc)}};
        if (immediate_read && dread && dready && read_due < 0) begin
            drvalid = 1;
            require(daddr < AVL_ADDR_WIDTH'(STORAGE/64), "DDR_IMMEDIATE_READ_ADDRESS");
            for (int i = 0; i < 64; i++) drdata[8*i+:8] = dmem[int'(daddr)*64+i];
        end
    end

    int native_state = 0, ack_ticks, native_off, native_base, native_bytes, done_ticks;
    bit native_write;
    always @(posedge pclk) begin
        pc++;
        if (prst) begin
            native_state = 0;
            ack_ticks = 0;
            fault_injected = 0;
        end else begin
            if (native_state == 0 && (preq || pwreq)) begin
                require(preq != pwreq, "PCIE_SINGLE_NATIVE_REQUEST");
                native_write = pwreq;
                native_base = int'(pwreq ? pwaddr : praddr);
                native_bytes = int'(pwreq ? pwbytes : prbytes);
                require(native_base >= 0 && native_base + native_bytes <= STORAGE &&
                        native_base%32 == 0 && native_bytes >= 4 && native_bytes <= 128 &&
                        native_bytes%4 == 0 && native_base%4096 + native_bytes <= 4096,
                        "PCIE_NATIVE_ALIGNMENT");
                native_state = 1;
                ack_ticks = 3 + pc%3;
                native_off = 0;
                if (native_write) pwrites++;
                else begin
                    preads++;
                    if (native_base >= 'h3fc0 && native_base < 'h4240) pci_payload_reads++;
                    if (native_base == 'h3fe0 || native_base == 'h4000) crossings++;
                end
            end
            if (native_state == 1) begin
                require(native_write ?
                        (pwreq && pwaddr == 64'(native_base) && pwbytes == 26'(native_bytes)) :
                        (preq && praddr == 64'(native_base) && prbytes == 26'(native_bytes)),
                        "PCIE_REQUEST_HOLD_UNTIL_ACK");
                ack_ticks--;
                if (pack_rd || pack_wr) native_state = 2;
            end else if (native_state == 2) begin
                if (!native_write && pwdone) begin
                    fault_injected = 1;
                    native_state = 4;
                end
                if (prwen || pwren) begin
                    if (native_write) begin
                        for (int i = 0; i < 32; i++) begin
                            if (native_off+i < native_bytes) pmem[native_base+native_off+i] = pwdata[8*i+:8];
                            else require(pwdata[8*i+:8] == 0, "PCIE_PADDING_ABOVE_DWORD_LENGTH");
                        end
                    end
                    native_off += 32;
                    if (native_off >= native_bytes) begin
                        native_state = native_write ? 3 : 0;
                        done_ticks = 5;
                    end
                end
            end else if (native_state == 3) begin
                done_ticks--;
                if (pwdone) native_state = 0;
            end else if (native_state == 4) require(!preq && !pwreq, "PCIE_REISSUE_BEFORE_NATIVE_RESET");
        end
    end
    always @(negedge pclk) begin
        pack_rd = !prst && native_state == 1 && ack_ticks <= 0 && !native_write;
        pack_wr = !prst && native_state == 1 && ack_ticks <= 0 && native_write;
        prwen = !prst && native_state == 2 && !native_write && !inject_fault && !pafull && pc%5 >= 2;
        pwren = !prst && native_state == 2 && native_write && pc%4 != 1;
        pwdone = !prst && ((native_state == 3 && done_ticks <= 0) ||
                         (native_state == 2 && !native_write && inject_fault));
        if (prwen) begin
            for (int i = 0; i < 32; i++)
                prdata[8*i+:8] = native_off+i < native_bytes ? pmem[native_base+native_off+i] : 8'hcd;
        end
    end

    task automatic wr(input int reg_index, input logic [63:0] value);
        @(negedge clk); #1;
        reg_addr = 18'(reg_index); reg_wdata = value; reg_write = 1;
        @(negedge clk); #1;
        reg_write = 0;
    endtask
    task automatic rd(input int reg_index, output logic [63:0] value);
        @(negedge clk); #1;
        reg_addr = 18'(reg_index); reg_read = 1;
        @(posedge clk); #1;
        require(reg_rvalid, "SOFTREG_REGISTERED_VALID");
        value = reg_rdata;
        @(negedge clk); #1;
        reg_read = 0;
    endtask
    task automatic check_reg(input int reg_index, input logic [63:0] value, input string description);
        logic [63:0] observed;
        rd(reg_index, observed);
        if (observed != value)
            $fatal(1, "CHECK:%s register=%0d got=%016h expected=%016h", description, reg_index, observed, value);
    endtask

    task automatic available(input logic [1:0] bits);
        logic [63:0] regval;
        for (int i = 0; i < 100; i++) begin
            rd(31, regval);
            if ((regval[1:0] & bits) == bits) return;
        end
        require(0, "TRANSPORT_NOT_AVAILABLE");
    endtask

    task automatic wait_finished(input logic [31:0] previous, input int expected_error, input bit have_result,
                                 output logic [63:0] elapsed);
        logic [63:0] state, seq;
        for (int i = 0; i < 12_000; i++) begin
            rd(22, seq);
            if (seq[31:0] == previous+1) begin
                rd(2, state);
                require(seq[63:32] == 32'(expected_error) &&
                        state == (64'(have_result) << 3 | (expected_error != 0 ? 64'd6 : 64'd2)),
                        "SOFTREG_STATUS_OR_SEQUENCE");
                rd(21, elapsed);
                require(elapsed > 0, "SOFTREG_HARDWARE_CYCLES");
                return;
            end
            require(seq[31:0] == previous, "SOFTREG_DUPLICATE_RETIREMENT");
        end
        require(0, "SOFTREG_COMMAND_DID_NOT_RETIRE");
    endtask

    task automatic command(input int opcode, input int err, input bit result, output logic [63:0] elapsed);
        logic [63:0] seq;
        rd(22, seq);
        wr(3, 64'(opcode));
        wait_finished(seq[31:0], err, result, elapsed);
    endtask
    task automatic reject_without_ownership(input int opcode, input int err);
        logic [63:0] seq, val;
        rd(22, seq);
        wr(3, 64'(opcode));
        rd(22, val);
        require(val[31:0] == seq[31:0] && val[63:32] == 32'(err), "REJECTED_COMMAND_ACQUIRED_OWNERSHIP");
    endtask

    task automatic stage_mem(input int addr, input int offset, input int count, input bit pci);
        logic [63:0] word64, elapsed;
        int n;
        for (int base = 0; base < count; base += 64) begin
            n = count - base < 64 ? count - base : 64;
            wr(4, 64'(addr+base)); wr(5, (pci ? 64'h100 : 0) | 64'(n));
            for (int i = 0; i < n; i += 8) begin
                word64 = 0;
                for (int j = 0; j < 8 && i+j < n; j++) word64[8*j+:8] = transfer[offset+base+i+j];
                wr(8+i/8, word64);
            end
            command(2, 0, 0, elapsed);
        end
    endtask

    task automatic read_mem(input int addr, input int count, input bit pci);
        logic [63:0] word64, elapsed, expected;
        wr(4,64'(addr)); wr(5,(pci ? 64'h100 : 0) | 64'(count));
        command(1,0,0,elapsed);
        for (int i = 0; i < 64; i += 8) begin
            expected = 0;
            for (int j = 0; j < 8 && i+j < count; j++)
                expected[8*j+:8] = pci ? pmem[addr+i+j] : dmem[addr+i+j];
            rd(8+i/8, word64);
            if (word64 != expected)
                $fatal(1,"CHECK:MEMORY_READ_LANES addr=%h offset=%0d got=%h expected=%h",addr,i,word64,expected);
        end
    endtask

    task automatic ddr_mailbox_checks;
        localparam int BASE = 'h7800;
        int reads_before, writes_before, immediate_before, read_stalls_before, write_stalls_before;
        logic [63:0] seq;
        reads_before = dreads;
        writes_before = dwrites;
        immediate_before = immediate_reads;
        write_stalls_before = stalled_writes;
        for (int i = 0; i < 192; i++) transfer[i] = 8'(37*i + 53*(i/64));
        force_waitrequest = 1;
        fork
            stage_mem(BASE,0,192,0);
            begin
                wait (dwrite);
                repeat (4) @(negedge dclk);
                #1;
                require(dwrites == writes_before && stalled_writes >= write_stalls_before+3,
                        "DDR_WRITE_NOT_STALLED");
                force_waitrequest = 0;
            end
        join
        for (int i = 0; i < 192; i++)
            require(dmem[BASE+i] == transfer[i], "DDR_SLOT_REUSE_WRITE_DATA");
        require(dwrites == writes_before+3, "DDR_SLOT_REUSE_WRITE_COUNT");

        immediate_read = 1;
        read_mem(BASE+64,64,0);
        read_mem(BASE,64,0);
        immediate_read = 0;
        require(immediate_reads == immediate_before+2 && dreads == reads_before+2, "DDR_SAME_CYCLE_VALID");

        // Keep the DDR controller live across role reset so the canceled read must drain.
        read_stalls_before = stalled_reads;
        force_waitrequest = 1;
        defer_read_valid = 1;
        wr(4,64'(BASE+128)); wr(5,64);
        rd(22,seq);
        wr(3,1);
        wait (dread);
        repeat (4) @(negedge dclk);
        #1;
        require(dreads == reads_before+2 && stalled_reads >= read_stalls_before+3,
                "DDR_RESET_READ_NOT_STALLED");
        force_waitrequest = 0;
        wait (dreads != reads_before+2);
        check_reg(22,seq,"DDR_RETIRED_BEFORE_READ_VALID");
        require(read_due >= 0 && !drvalid, "DDR_RESET_REQUIRES_PENDING_READ");
        @(negedge clk); #1; rst = 1; check_stale_ddr_response = 1;
        repeat (6) @(negedge clk);
        #1; rst = 0;
        check_reg(22,0,"DDR_RESET_CANCELED_SEQUENCE");
        repeat (12) begin
            @(negedge clk);
            require(!dut.role.ddr_idle, "DDR_RESET_DRAIN_OWNERSHIP");
        end
        require(read_due >= 0 && dreads == reads_before+3 && dwrites == writes_before+3,
                "DDR_RESET_DRAIN_COMMAND_COUNT");
        #1; defer_read_valid = 0;
        wait (read_due < 0);
        available(1);
        check_reg(22,0,"DDR_STALE_READ_RETIRED");
        check_reg(8,0,"DDR_STALE_READ_UPDATED_STAGING");
        check_stale_ddr_response = 0;
        read_mem(BASE+64,64,0);
        check_reg(22,1,"DDR_RECOVERY_SEQUENCE");
        require(dreads == reads_before+4 && dwrites == writes_before+3, "DDR_SLOT_REUSE_COMMAND_COUNT");
        $display("DDR_MAILBOX_WITNESS reads=%0d writes=%0d same_cycle=%0d stalled_reads=%0d stalled_writes=%0d reset_drain=1",
                 dreads-reads_before,dwrites-writes_before,immediate_reads-immediate_before,
                 stalled_reads-read_stalls_before,stalled_writes-write_stalls_before);
    endtask

    task automatic put(input int i, input logic [63:0] word64, input int count);
        for (int j=0; j<count; j++) transfer[i+j] = word64[8*j+:8];
    endtask
    task automatic write_case_mem(input int addr, input int count, input bit pci);
        if (pci) begin
            for (int i=0; i<count; i++) pmem[addr+i] = transfer[i];
        end else stage_mem(addr,0,count,0);
    endtask

    task automatic check_packet_result(input int n, input int q, input int result_status, input int flags,
                                       input logic [31:0] cookie, crc32, hash32, input logic [63:0] crc64);
        check_reg(24,64'(crc32),"SHELL_CRC32C");
        check_reg(25,crc64,"SHELL_CRC64");
        check_reg(26,{hash32,32'(result_status == 0 ? n : 0)},"SHELL_META_HASH_BYTES");
        check_reg(27,64'(result_status << 16 | q << 8 | flags),"SHELL_META_FLAGS_COMPLETION");
        check_reg(28,{cookie,32'(result_status == 0 ? n : 0)},"SHELL_COMPLETION_COOKIE");
    endtask

    task automatic wait_result;
        logic [63:0] state;
        for (int i=0; i<12_000; i++) begin
            rd(2,state);
            if (state[3]) return;
        end
        require(0,"SHELL_BATCH_COMPLETION_MISSING");
    endtask

    task automatic packet_case(input int fd, input bit pci, input int batch);
        int q, n, declared, split, result_status, flags, old_payload_reads, old_crossings;
        logic [31:0] cookie, crc32, hash32;
        logic [63:0] crc64, elapsed, seq;
        require($fscanf(fd,"%d %d %d %d %h %d %h %h %h %h", q,n,declared,split,cookie,result_status,
                        crc32,crc64,hash32,flags) == 10, "SHELL_FIXTURE_FIELDS");
        for (int i = 0; i < n; i++)
            require($fscanf(fd,"%h",stimulus[i]) == 1, "SHELL_FIXTURE_DATA");
        for (int i = 0; i < (split == 0 ? n : split); i++) transfer[i] = stimulus[i];
        write_case_mem(PAY0, split == 0 ? n : split, pci);
        if (split != 0) begin
            for (int i = 0; i < n-split; i++) transfer[i] = stimulus[split+i];
            write_case_mem(PAY1,n-split,pci);
        end
        for (int i = 0; i < 32; i++) transfer[i] = 0;
        put(0,64'(PAY0),8); put(8,64'(split == 0 ? n : split),4);
        if (split != 0) begin
            put(16,64'(PAY1),8); put(24,64'(n-split),4);
        end
        write_case_mem(SG,split == 0 ? 16 : 32,pci);
        for (int i = 0; i < 32; i++) transfer[i] = 0;
        put(0,64'(SG),8); put(8,64'(declared),4); put(12,split == 0 ? 1 : 2,1); put(16,64'(cookie),4);
        write_case_mem(RING,32,pci);
        if (batch > 1)
            for (int slot=1; slot<batch; slot++)
                for (int j=0; j<32; j++) dmem[RING+slot*32+j] = transfer[j];
        wr(5, pci ? 'h100 : 0);
        wr(16,64'(RING));
        wr(17,64'(n <= 65 ? 256 : 1024) << 32 | 64'(n <= 65 ? 256 : 1024) << 16 |
              64'd64 << 4 | 64'h8 | 64'(q));
        wr(18,64'h01000000);
        command(3,0,0,elapsed);
        check_reg(23,64'(q*8),"SOFTREG_CONFIG_CONTROL");
        wr(19,64'(batch));
        old_payload_reads = pci_payload_reads;
        old_crossings = crossings;
        payload_pos = 0;
        payload_packets = 0;
        expected_payload_bytes = result_status == 0 ? n : 0;
        expect_payload = 1;
        if (batch == 1) begin
            command(4,result_status != 0 ? 6 : 0,1,elapsed);
            check_packet_result(n,q,result_status,flags,cookie,crc32,hash32,crc64);
            wr(20,1);
        end else begin
            expected_ring_reads = batch;
            observed_ring_reads = 0;
            rd(22,seq);
            wr(3,4);
            repeat(batch) begin
                wait_result();
                check_packet_result(n,q,result_status,flags,cookie,crc32,hash32,crc64);
                wr(20,1);
            end
            wait_finished(seq[31:0],result_status != 0 ? 6 : 0,0,elapsed);
            require(observed_ring_reads == batch,"SHELL_BATCH_DESCRIPTOR_COUNT");
            expected_ring_reads = 0;
            $display("MATCHED_FPGA_SIM cookie=%08x descriptors=%0d credited_bytes=%0d command_cycles=%0d",
                     cookie,batch,result_status == 0 ? batch*n : 0,elapsed);
        end
        expect_payload = 0;
        require(payload_packets == (result_status == 0 ? batch : 0) && payload_pos == 0,
                "SHELL_PAYLOAD_PACKET_COUNT");
        check_reg(23,64'(q*8),"SOFTREG_POST_CONTROL");
        if (pci && result_status != 0)
            require(pci_payload_reads == old_payload_reads, "INVALID_SG_READ_PAYLOAD");
        if (pci && n == 513) begin
            require(crossings >= old_crossings+2, "PCIE_4K_SPLIT_NOT_OBSERVED");
            $display("PCIE_UNALIGNED_513 native_reads=%0d cycles=%0d",pci_payload_reads-old_payload_reads,elapsed);
        end
        check_reg(2,result_status != 0 ? 6 : 2,"SOFTREG_RESULT_ACK");
        $display("SHELL_CASE transport=%s cookie=%08x cycles=%0d status=%0d",
                 pci ? "PCIe" : "DDR",cookie,elapsed,result_status);
        case_marker++;
    endtask

    initial begin
        string fixture;
        int fd, rows, prior_reads;
        logic [63:0] elapsed, seq, probe;
        require($value$plusargs("fixture=%s",fixture), "SHELL_FIXTURE_ARG");
        repeat(13) @(negedge clk);
        #1; rst = 0; drst = 0; prst = 0;
        available(3);
        check_reg(0,64'h4655524e41434558,"SOFTREG_MAGIC");
        check_reg(1,64'h0002000046583033,"SOFTREG_IDENTITY");
        require(id == 32'h46583033 && version == 32'h00020000,"LONGSPEAK_IDENTITY_PINS");
        reject_without_ownership(99,2);
        wr(6,'h1000); wr(7,64'(STORAGE));

        for (int j=0; j<140; j++) dmem['h7000+j] = 8'ha7;
        for (int j=0; j<63; j++) transfer[j] = 8'(j*37+9);
        stage_mem('h703e,0,63,0);
        for (int j=0; j<140; j++) begin
            if (j>=62 && j<125) require(dmem['h7000+j] == transfer[j-62],"DDR_EXACT_UNALIGNED_WRITE");
            else require(dmem['h7000+j] == 8'ha7,"DDR_WRITE_BYTE_ENABLE_GUARD");
        end
        read_mem('h703d,64,0);
        wr(4,'h7fffffff); wr(5,2);
        command(1,3,0,elapsed);

        for (int j=0; j<96; j++) pmem['h7600+j] = 8'hbb;
        stage_mem('h7620,0,37,1);
        for (int j=0; j<96; j++) begin
            if (j>=32 && j<69) require(pmem['h7600+j] == transfer[j-32],"PCIE_EXACT_WRITE");
            else if (j<72 && j>=69) require(pmem['h7600+j] == 0,"PCIE_DWORD_PADDING");
            else require(pmem['h7600+j] == 8'hbb,"PCIE_WRITE_GUARD");
        end
        read_mem('h761f,39,1);
        prior_reads = preads;
        wr(4,'h0fff); wr(5,'h101);
        command(1,3,0,elapsed);
        require(preads == prior_reads,"PCIE_APERTURE_REJECT_NO_REQUEST");

        for (int pci = 0; pci < 2; pci++) begin
            fd = $fopen(fixture,"r");
            require(fd != 0 && $fscanf(fd,"%d",rows) == 1 && rows == 5,"SHELL_FIXTURE_OPEN");
            repeat (rows) packet_case(fd,1'(pci),1);
            require($feof(fd) || $fscanf(fd,"%d",prior_reads) != 1,"SHELL_FIXTURE_TRAILING_ROWS");
            $fclose(fd);
        end
        fd = $fopen(fixture,"r");
        require(fd != 0 && $fscanf(fd,"%d",rows) == 1 && rows == 5,"SHELL_BATCH_FIXTURE_OPEN");
        repeat(4) packet_case(fd,0,64);
        $fclose(fd);

        wr(4,'h7620); wr(5,'h140);
        rd(22,seq);
        inject_fault = 1;
        wr(3,1);
        wait (preq);
        wr(4,'h4560);
        rd(4,probe);
        require(probe == 'h7620,"STAGING_WRITE_DURING_OWNERSHIP");
        wait_finished(seq[31:0],4,0,elapsed);
        repeat (40) @(negedge clk);
        require(fault_injected && abort_results == 1,"FAULT_DRAIN_OBSERVED_ONCE");
        prior_reads = preads;
        reject_without_ownership(1,4);
        require(preads == prior_reads,"NO_NEW_REQUEST_WHILE_FAILED");
        @(negedge pclk); #1; prst = 1;
        inject_fault = 0;
        repeat (13) @(negedge pclk);
        #1; prst = 0;
        available(3);
        read_mem('h7620,37,1);
        read_mem('h703e,63,0);
        require(preads > 0 && pwrites > 0 && dreads > 0 && dwrites > 0 && pc_results > 0 &&
                result_before_rx > 0 && rx_before_result > 0,"TRANSPORT_WITNESSES");
        ddr_mailbox_checks();
        $display("PASS shell cases=%0d ddr_reads=%0d ddr_writes=%0d pcie_reads=%0d pcie_writes=%0d cpl_first=%0d rx_first=%0d abort=%0d",
                 case_marker,dreads,dwrites,preads,pwrites,result_before_rx,rx_before_result,abort_results);
        $finish;
    end

    initial begin
        repeat(1_000_000) @(posedge clk);
        $fatal(1,"CHECK:SHELL_CYCLE_WATCHDOG case=%0d",case_marker);
    end
endmodule
