# The shell owns the clocks. Cut only the asynchronous inputs to the mailbox
# synchronizers; their second stages and the DDR command/return logic stay timed.
set furnace_ddr_scope {*furnace_ddr_mailbox:ddr_mailbox|}
foreach {furnace_launch furnace_capture} {
    request_q request_sync
    acknowledge_q acknowledge_sync
    destination_idle_q idle_sync
    destination_available_q available_sync
    source_reset_q source_reset_sync
    source_reset_ack_q source_reset_ack_sync
    destination_reset_q destination_reset_sync
    destination_reset_ack_q destination_reset_ack_sync
} {
    set furnace_from [get_keepers "$furnace_ddr_scope$furnace_launch"]
    set furnace_to [get_keepers "$furnace_ddr_scope$furnace_capture\[0\]"]
    if {[get_collection_size $furnace_from] != 1 || [get_collection_size $furnace_to] != 1} {
        error "Furnace DDR mailbox synchronizer endpoints do not match $furnace_launch -> $furnace_capture"
    }
    set_false_path -from $furnace_from -to $furnace_to
}
set furnace_amm_ready [get_keepers {*furnace_ddr_mailbox:ddr_mailbox|amm_ready_sync[0]}]
if {[get_collection_size $furnace_amm_ready] != 1} {
    error "Furnace DDR ready synchronizer is missing"
}
set_false_path -to $furnace_amm_ready

set furnace_ddr_reset_pins [get_pins -compatibility_mode -nocase -nowarn {
    *furnace_ddr_mailbox:ddr_mailbox|ddr_release[*]|clrn
    *furnace_ddr_mailbox:ddr_mailbox|ddr_release[*]|prn
}]
if {[get_collection_size $furnace_ddr_reset_pins] > 0} {
    set_false_path -to $furnace_ddr_reset_pins
}

# TimeQuest 17.1 max delay includes clock network delays. D_CAPTURE adds a
# DDR user cycle (~3.75 ns) after synchronization; use only 3.5 ns of that
# extra cycle on command setup and keep the return budget unchanged.
# Both bundles are held through the handshake, so unrelated phase cannot define hold.
set furnace_ddr_cmd_from [get_keepers {*furnace_ddr_mailbox:ddr_mailbox|command_q[*]}]
set furnace_ddr_cmd_to [get_keepers {
    *furnace_ddr_mailbox:ddr_mailbox|write_q
    *furnace_ddr_mailbox:ddr_mailbox|amm_address[*]
    *furnace_ddr_mailbox:ddr_mailbox|amm_writedata[*]
    *furnace_ddr_mailbox:ddr_mailbox|mask_q[*]
}]
set furnace_ddr_rsp_from [get_keepers {*furnace_ddr_mailbox:ddr_mailbox|response_q[*]}]
set furnace_ddr_rsp_to [get_keepers {*furnace_ddr_mailbox:ddr_mailbox|read_data[*]}]
foreach {furnace_from furnace_to furnace_delay} [list \
    $furnace_ddr_cmd_from $furnace_ddr_cmd_to 9.500 \
    $furnace_ddr_rsp_from $furnace_ddr_rsp_to 6.000] {
    if {[get_collection_size $furnace_from] == 0 || [get_collection_size $furnace_to] == 0} {
        error "Furnace DDR mailbox bundled-data endpoints do not match RTL"
    }
    set_max_delay -from $furnace_from -to $furnace_to $furnace_delay
    set_false_path -hold -from $furnace_from -to $furnace_to
}
unset furnace_ddr_scope furnace_launch furnace_capture furnace_amm_ready furnace_ddr_reset_pins \
    furnace_ddr_cmd_from furnace_ddr_cmd_to furnace_ddr_rsp_from furnace_ddr_rsp_to \
    furnace_from furnace_to furnace_delay
