# Reglas de negocio → pruebas · treasuryforge

Ésta es la compuerta real del proyecto (más que el % de cobertura): cada regla del dominio tiene al menos una
prueba que falla si la regla se rompe. Formato `archivo::prueba`. Las pruebas parametrizadas cuentan una vez por
caso. Las marcadas **(nueva)** se agregaron en la revisión del 2026-11-19; las **(nueva 24-nov)**, al pasar a
mutmut 3. Las secciones 9 a 14 son de la ronda de aportes (invariantes entre corridas y tras caídas, cuadres,
oráculo por regla, banderas y caché).

Además de estas pruebas, la puerta de mutación (`scripts/mutation.sh` con mutmut 3, ≥ 85 % por componente,
44 componentes) comprueba que las pruebas de cada módulo matan las mutaciones de su código.

## 1. Motor de políticas (`treasuryforge/policy.py`) — las 8 reglas duras

| # | Regla | Pruebas |
|---|---|---|
| — | Las 8 reglas se evalúan en el orden documentado; la primera violada nombra la negación | `tests/core/test_reglas_precedencia.py::test_the_8_rules_fire_in_their_documented_order` **(nueva)** · `tests/core/test_reglas_precedencia.py::test_each_rule_alone_denies_with_its_own_name` (8 casos) **(nueva)** |
| — | Toda negación empieza con `DENY:<regla>`; lo permitido es exactamente `ALLOW` | `tests/core/test_policy_mutation.py::test_every_denial_reason_starts_with_DENY_and_names_the_rule` · `tests/core/test_policy_mutation.py::test_allow_reason_is_exactly_ALLOW` |
| 1 | Interruptor de paro: niega todo | `tests/core/test_policy.py::test_kill_switch_denies_everything` |
| 2 | Freno por drawdown: se dispara bajo el piso y **se queda disparado** (transición inválida: disparado → libre) | `tests/core/test_policy.py::test_circuit_breaker_trips_and_stays_tripped` · `tests/core/test_policy_mutation.py::test_breaker_at_exactly_the_floor_does_not_trip` · `tests/core/test_policy_stateful.py::test_policy_machine` (invariante `breaker_is_latched`) · `tests/core/test_end_to_end.py::test_crash_trips_breaker_and_halts_trading` |
| 3 | Datos viejos: niega si la edad supera el presupuesto; inerte sin presupuesto o sin edad | `tests/core/test_policy_phase2.py::test_staleness_denies_old_data` · `tests/core/test_policy_phase2.py::test_staleness_allows_fresh_data` · `tests/core/test_policy_phase2.py::test_staleness_inert_without_age_or_budget` · `tests/core/test_policy_mutation.py::test_staleness_exactly_at_budget_is_allowed` |
| 4 | Lista de símbolos permitidos | `tests/core/test_policy.py::test_symbol_allowlist` |
| 5 | Tope por operación (y piso mínimo del exchange) | `tests/core/test_policy.py::test_per_tx_notional_cap` · `tests/core/test_policy_mutation.py::test_notional_exactly_at_cap_is_allowed` · `tests/core/test_policy_phase2.py::test_min_notional_floor_rejects_dust` · `tests/core/test_policy_phase2.py::test_min_notional_floor_allows_at_or_above` · `tests/core/test_policy_mutation.py::test_min_notional_epsilon_boundary_is_exact` |
| 6 | Límite de tasa por ventana móvil, que se recupera al pasar la ventana | `tests/core/test_policy.py::test_rate_limit_blocks_after_n_in_window` · `tests/core/test_policy.py::test_rate_limit_recovers_after_window_passes` · `tests/core/test_policy_mutation.py::test_prune_evicts_a_fill_exactly_at_the_window_cutoff` |
| 7 | Presupuesto de gasto por ventana (cierra el drenaje por goteo) | `tests/core/test_policy_phase2.py::test_spend_budget_blocks_drip_drain` · `tests/core/test_policy_phase2.py::test_spend_budget_recovers_after_window` · `tests/core/test_policy_mutation.py::test_spend_budget_epsilon_boundary_is_exact` |
| 8 | Solvencia: la compra paga comisión; la venta no excede lo que se tiene | `tests/core/test_policy.py::test_solvency_buy_needs_quote` · `tests/core/test_policy.py::test_solvency_sell_needs_base` · `tests/core/test_policy_mutation.py::test_solvency_buy_cost_includes_fee_multiplicatively` · `tests/core/test_policy_mutation.py::test_solvency_sell_exactly_at_holdings_is_allowed` |
| — | La configuración es inmutable (el agente no cambia sus límites) | `tests/core/test_policy_phase2.py::test_config_is_immutable` |
| — | Sólo lo ejecutado consume tasa y presupuesto; lo negado no | `tests/core/test_policy_phase2.py::test_spend_budget_only_debits_on_fills_not_denials` · `tests/core/test_reglas_precedencia.py::test_denied_intents_never_consume_the_rate_limit` **(nueva)** |
| — | Lo permitido nunca rompe tope, freno ni solvencia sobre historias arbitrarias | `tests/core/test_policy_stateful.py::test_policy_machine` (Hypothesis, 200 historias × 40 pasos) |
| — | Cada regla coincide con el oráculo escrito a mano (sección 11) | `tests/core/test_oraculo_politica.py::test_the_engine_matches_the_hand_written_oracle_rule_by_rule` |

## 2. Estado a prueba de caídas y auditoría (`journal.py`, `audit.py`)

| Regla | Pruebas |
|---|---|
| El freno disparado sobrevive a un `kill -9` real del proceso | `tests/core/test_crash_safety.py::test_breaker_survives_a_hard_process_crash` |
| `snapshot/restore` conserva el freno y el ancla del drawdown | `tests/core/test_policy_phase2.py::test_snapshot_restore_preserves_tripped_breaker` · `tests/core/test_policy_phase2.py::test_snapshot_restore_preserves_drawdown_anchor` · `tests/core/test_policy_mutation.py::test_restore_repopulates_the_spend_window` |
| El checkpoint es atómico y el WAL tolera una última línea rota | `tests/core/test_crash_safety.py::test_checkpoint_is_atomic_valid_json` · `tests/core/test_crash_safety.py::test_ledger_tolerates_a_torn_final_line` |
| La cadena HMAC verifica intacta y detecta edición o borrado | `tests/core/test_crash_safety.py::test_audit_chain_verifies_when_intact` · `tests/core/test_crash_safety.py::test_audit_chain_detects_tampering` · `tests/core/test_crash_safety.py::test_audit_chain_detects_deletion` |

## 3. Órdenes idempotentes (`orders.py`) — máquina de estados

`PLACING → SUBMITTED → FILLED` · `PLACING → REJECTED` · `PLACING → UNKNOWN → FILLED | OPEN` · `FILLED` y `REJECTED` terminales.

| Regla / transición | Pruebas |
|---|---|
| Camino feliz: una sola colocación y llenado | `tests/core/test_orders_idempotency.py::test_happy_path_places_once_and_fills` |
| **Inválida** `FILLED → otra colocación`: reenviar reproduce el resultado | `tests/core/test_orders_idempotency.py::test_resubmit_replays_fill_without_a_second_place` |
| `UNKNOWN` (timeout) se **reconcilia antes de reintentar**; si llegó, no se duplica | `tests/core/test_orders_idempotency.py::test_indeterminate_then_reconcile_finds_the_fill` |
| Reintento seguro con el **mismo** `origin_id`, acotado a `max_attempts` | `tests/core/test_orders_idempotency.py::test_indeterminate_not_landed_retries_same_origin_id` · `tests/core/test_orders_idempotency.py::test_attempts_counts_and_max_attempts_default_is_three` |
| **Inválida** `REJECTED → reintento`, ni por reenvío ni por reinicio | `tests/core/test_orders_idempotency.py::test_non_retryable_is_rejected_and_not_retried` · `tests/core/test_orders_idempotency.py::test_fatal_auth_is_rejected` · `tests/core/test_reglas_precedencia.py::test_rejected_is_terminal_across_resubmit_and_restart` **(nueva)** |
| **Inválida** `OPEN → nueva colocación` (una orden en libro nunca se re-publica) | `tests/core/test_orders_idempotency.py::test_submitted_but_unfilled_is_open_and_not_reposted` |
| Al reiniciar sólo se reconcilia, nunca se coloca; se saltan las terminales | `tests/core/test_orders_idempotency.py::test_recover_reconciles_inflight_order_after_restart` · `tests/core/test_orders_idempotency.py::test_recover_skips_terminal_orders` · `tests/core/test_orders_idempotency.py::test_recover_processes_nonterminal_after_a_terminal` · `tests/core/test_orders_idempotency.py::test_recover_marks_resting_order_open_only_when_it_has_an_oid` |
| Cada transición queda en el journal | `tests/core/test_orders_idempotency.py::test_journal_records_each_transition_with_kind_and_event` |

## 4. Guardas de ejecución en vivo (`watchdog.py`, `preflight.py`, `staleness.py`, `service.py`, `live.py`)

| Regla | Pruebas |
|---|---|
| *Dead-man's switch*: dispara una vez al expirar, **queda con cierre** y rechaza latidos después (transición inválida: disparado → latiendo) | `tests/core/test_watchdog.py::test_supervise_trips_once_when_expired` · `tests/core/test_watchdog.py::test_beat_is_refused_after_trip` · `tests/core/test_watchdog.py::test_crash_mid_trip_refires` · `tests/core/test_watchdog.py::test_reset_clears_the_latch` |
| Preflight de arranque: cualquier verificación en rojo detiene (modo implícito, sin credenciales, topes en cero, reloj, datos viejos) | `tests/core/test_preflight.py::test_implicit_mode_halts` · `tests/core/test_preflight.py::test_missing_credentials_halts` · `tests/core/test_preflight.py::test_zero_caps_halts` · `tests/core/test_preflight.py::test_live_requires_spend_cap` · `tests/core/test_preflight.py::test_kill_switch_latched_halts` · `tests/core/test_preflight.py::test_stale_data_halts` · `tests/core/test_preflight.py::test_clock_skew_halts_live` |
| Datos frescos y reloj sano en cada paso (futuro, reloj hacia atrás, deriva) | `tests/core/test_staleness.py::test_stale_data_boundary_is_inclusive` · `tests/core/test_staleness.py::test_future_data_halts` · `tests/core/test_staleness.py::test_wall_clock_backward_halts` · `tests/core/test_staleness.py::test_clock_drift_halts` |
| El servicio es *fail-closed*: preflight en rojo nunca opera; reconcilia antes del ciclo; error inesperado detiene | `tests/core/test_service.py::test_safe_halted_on_bad_preflight_never_trades` · `tests/core/test_service.py::test_recovers_inflight_order_before_the_loop` · `tests/core/test_service.py::test_fails_closed_on_unexpected_exception` · `tests/core/test_run_live.py::test_main_safe_halts_without_explicit_mode` |
| En vivo, datos viejos o una negación de la política no colocan nada | `tests/core/test_live.py::test_stale_data_halts_and_places_nothing` · `tests/core/test_live.py::test_policy_denial_blocks_order` |
| El latido se escribe de forma atómica (temporal `.tmp` junto al archivo, se borra si la escritura falla) y el disparo deja registrado cuándo latió por última vez y por qué se disparó; `reset` reabre el cierre | `tests/core/test_watchdog.py::test_heartbeat_is_written_through_a_tmp_file_in_the_same_directory` **(nueva 24-nov)** · `tests/core/test_watchdog.py::test_failed_write_leaves_no_tmp_file_and_keeps_the_error` **(nueva 24-nov)** · `tests/core/test_watchdog.py::test_trip_persists_the_last_beat_time_and_the_reason` **(nueva 24-nov)** · `tests/core/test_watchdog.py::test_reset_persists_the_recovery_time_and_an_open_latch` **(nueva 24-nov)** |
| En vivo, cada guarda decide con los datos de ESE paso (ambos relojes, tick y cartera, edad medida de los datos, símbolo y origen de la orden) y el resultado lleva el motivo y el desenlace del gestor de órdenes | `tests/core/test_live.py::test_step_feeds_the_monotonic_clock_to_the_gate` **(nueva 24-nov)** · `tests/core/test_live.py::test_stale_halt_carries_the_gate_reason` **(nueva 24-nov)** · `tests/core/test_live.py::test_agent_decides_on_the_tick_and_wallet_it_was_given` **(nueva 24-nov)** · `tests/core/test_live.py::test_policy_gets_the_measured_data_age` **(nueva 24-nov)** · `tests/core/test_live.py::test_order_is_submitted_with_the_intent_origin_and_symbol` **(nueva 24-nov)** · `tests/core/test_live.py::test_unmapped_order_state_reports_submitted_with_its_outcome` **(nueva 24-nov)** |
| Preflight de armado: autorización del agente (sin distinguir mayúsculas), colateral, relevo fresco, freno, nivel micro; sin las dependencias de firma **no arma** | `tests/core/test_preflight_arm.py::test_arm_preflight_success` · `tests/core/test_preflight_arm.py::test_arm_preflight_auth_is_case_insensitive` · `tests/core/test_preflight_arm.py::test_arm_preflight_unauthorized_agent` · `tests/core/test_preflight_arm.py::test_arm_preflight_low_collateral` · `tests/core/test_preflight_arm.py::test_arm_preflight_stale_relay` · `tests/core/test_preflight_arm.py::test_arm_preflight_tripped_breaker` · `tests/core/test_preflight_arm.py::test_arm_preflight_fails_closed_without_signing_deps` **(nueva)** |

## 5. Billetera y ciclo de simulación (`wallet.py`, `runner.py`)

| Regla | Pruebas |
|---|---|
| La billetera nunca queda negativa | `tests/core/test_wallet_executor.py::test_wallet_refuses_to_go_negative` · `tests/core/test_end_to_end.py::test_balances_never_go_negative_over_a_full_run` · `tests/core/test_policy_stateful.py::test_policy_machine` (invariante `balances_never_negative`) |
| Conservación: el sistema sólo pierde fricción, nunca crea valor | `tests/core/test_end_to_end.py::test_no_value_created_conservation` · `tests/core/test_wallet_executor.py::test_round_trip_only_loses_fees_and_slippage` |
| Determinismo: misma semilla, mismo resultado bit a bit | `tests/core/test_end_to_end.py::test_run_is_deterministic` |

## 6. Protocolo de capital (`maturity.py`, `promotion_gate.py`, `loss_limits.py`, `deployment_gate.py`)

| Regla | Pruebas |
|---|---|
| Niveles de capital en rampa; avanzar exige tiempo **y** volumen; el nivel tope no avanza; sólo se avanza al siguiente | `tests/core/test_capital_protocol.py::test_tier_caps_ramp` · `tests/core/test_capital_protocol.py::test_advance_needs_time_AND_volume` · `tests/core/test_capital_protocol.py::test_advance_boundary_inclusive` |
| Promoción sólo si pasan todas las compuertas; cualquiera veta; vivo peor que la sombra veta | `tests/core/test_capital_protocol.py::test_promotion_passes_only_when_all_gates_pass` · `tests/core/test_capital_protocol.py::test_each_gate_can_veto` · `tests/core/test_capital_protocol.py::test_live_worse_than_shadow_vetoes` · `tests/core/test_capital_protocol.py::test_empty_decision_not_promoted` |
| Frenos por pérdida diaria, semanal, mensual, errores y brecha con la sombra | `tests/core/test_capital_protocol.py::test_each_breaker_trips` · `tests/core/test_capital_protocol.py::test_breaker_boundaries_inclusive` · `tests/core/test_capital_protocol.py::test_breakers_clear_when_healthy` |
| Despliegue sólo con DSR, APR y días suficientes; bloqueada, la estrategia ni consulta su señal | `tests/core/test_deployment_gate.py::test_dsr_gate_isolated` · `tests/core/test_deployment_gate.py::test_apr_gate_isolated` · `tests/core/test_deployment_gate.py::test_days_gate_isolated` · `tests/core/test_deployment_gate.py::test_gated_strategy_stays_hold_and_never_consults_signal_when_blocked` |

## 7. Riesgo (`risk/*`)

| Regla | Pruebas |
|---|---|
| Escalera de etapas: KILL > DEMOTE > PROMOTE > HOLD | `tests/risk/test_stages.py::test_kill_beats_everything_else` · `tests/risk/test_stages.py::test_demote_on_edge_retention` · `tests/risk/test_stages.py::test_promote_when_all_criteria_met` · `tests/risk/test_stages.py::test_hold_on_mixed_metrics` |
| **Transiciones inválidas** de la escalera: no salta peldaños, sólo KILL llega a DEAD, DEAD es absorbente, no hay promoción más allá del tope ni degradación bajo PAPER_LIVE, el capital sigue al peldaño | `tests/core/test_reglas_precedencia.py::test_stage_ladder_never_makes_an_invalid_transition` (6 etapas × 5 perfiles) **(nueva)** · `tests/risk/test_stages.py::test_dead_stays_dead` · `tests/risk/test_stages.py::test_cannot_promote_past_capped` · `tests/risk/test_stages.py::test_demote_floor_is_paper_live` |
| Brecha backtest → vivo: datos insuficientes, sin ventaja, ventaja extinta, brecha grande o fuga por deslizamiento rechazan | `tests/risk/test_live_gap.py::test_insufficient_live_data` · `tests/risk/test_live_gap.py::test_no_backtest_edge` · `tests/risk/test_live_gap.py::test_edge_decayed_when_live_negative` · `tests/risk/test_live_gap.py::test_backtest_live_gap_when_degraded` · `tests/risk/test_live_gap.py::test_execution_edge_leak_on_slippage` · `tests/risk/test_live_gap.py::test_approve_stage_1_when_survives` |
| Riesgo de ruina: compuertas estrictas (ventaja, crecimiento, Kelly, ruina, drawdown esperado) | `tests/risk/test_risk_of_ruin.py::test_policy_rejects_full_kelly_on_ruin` · `tests/risk/test_risk_of_ruin.py::test_policy_rejects_negative_edge` · `tests/risk/test_ruin_mutation.py::test_edge_gate_is_strict` · `tests/risk/test_ruin_mutation.py::test_expected_drawdown_gate_is_strict` · `tests/risk/test_ruin_mutation.py::test_risk_of_ruin_gate_is_strict` |
| Los estadísticos dan lo mismo en Python 3.11 y 3.12 (serie constante ⇒ Sharpe 0) | `tests/backtest/test_sizing_backtest.py::test_sharpe_sign_and_zero` (en la matriz 3.11 + 3.12 del CI) |

## 8. API HTTP (`api/main.py`) — job `api` del CI

| Regla | Pruebas |
|---|---|
| Las negaciones vienen del motor real y nombran la regla | `api/tests/test_api.py::test_evaluate_allows_a_normal_trade` · `api/tests/test_api.py::test_evaluate_denials_name_the_rule` (4 casos) |
| Entrada inválida no llega al motor (422) y una configuración inválida responde 400 | `api/tests/test_api.py::test_evaluate_rejects_invalid_input` · `api/tests/test_api.py::test_evaluate_rejects_a_malformed_config` · `api/tests/test_api.py::test_backtest_rejects_out_of_range_ticks` |
| El escenario de caída dispara el freno y la cadena de auditoría verifica | `api/tests/test_api.py::test_backtest_crash_trips_the_breaker_and_the_audit_chain_verifies` · `api/tests/test_api.py::test_audit_sample_is_a_verified_chain_and_clamps_n` |

## 9. Invariantes entre corridas y tras caídas

El WAL del Runner lleva `genesis` (estado al arrancar), `anchor` (ancla del drawdown), `fill` (con símbolo,
moneda de la comisión y nocional) y `trip` (freno), cada evento con `seq`; el checkpoint guarda `wal_seq`.
`ledger_replay.verify` comprueba los dos primeros invariantes **al final de cada corrida** (`report.discrepancies`).

| Invariante | Pruebas |
|---|---|
| El checkpoint nunca va adelante del WAL y dice qué evento ya incluye | `tests/core/test_journal_wal.py::test_checkpoint_records_the_last_wal_event_it_includes` · `tests/core/test_wal_replay.py::test_a_checkpoint_ahead_of_its_wal_is_reported` |
| Reproducir el WAL desde cero da el estado del checkpoint (dinero bit a bit; decisiones futuras en forma canónica) | `tests/core/test_wal_replay.py::test_replaying_the_wal_from_scratch_gives_exactly_the_checkpoint` · `tests/core/test_wal_replay.py::test_the_wal_alone_reproduces_the_live_wallet_and_every_future_decision` · `tests/core/test_wal_replay.py::test_property_replay_equals_recovery_for_arbitrary_runs` (Hypothesis) |
| Recuperar = checkpoint + la cola del WAL que le falta | `tests/core/test_wal_replay.py::test_recovery_applies_only_the_wal_tail_the_checkpoint_lacks` · `tests/core/test_wal_replay.py::test_events_of_other_kinds_are_ignored_by_the_replay` · `tests/core/test_wal_replay.py::test_an_event_before_any_genesis_cannot_be_replayed` |
| Control negativo: un llenado borrado o alterado en el WAL se reporta | `tests/core/test_wal_replay.py::test_a_fill_missing_from_the_wal_is_reported` · `tests/core/test_wal_replay.py::test_an_altered_fill_price_is_reported` |
| Un SIGKILL real en cada escritura durable (WAL, checkpoint, auditoría; antes y a media escritura) recupera exacto y conserva el freno | `tests/core/test_wal_replay.py::test_a_sigkill_at_every_durable_write_recovers_exactly_and_keeps_the_breaker` |
| Una línea rota por una caída no se come el evento siguiente | `tests/core/test_journal_wal.py::test_first_event_after_a_torn_write_is_not_lost` · `tests/core/test_journal_wal.py::test_reopen_cuts_the_torn_tail_and_keeps_every_complete_line` · `tests/core/test_journal_wal.py::test_a_torn_first_line_leaves_an_empty_ledger` · `tests/core/test_journal_wal.py::test_a_torn_tail_longer_than_one_scan_chunk_is_cut_to_the_last_newline` |
| `seq` es monótono y sigue al reabrir (también sobre un WAL de una versión anterior) | `tests/core/test_journal_wal.py::test_seq_is_monotonic_and_continues_across_reopen` · `tests/core/test_journal_wal.py::test_ledger_without_seq_from_an_older_version_starts_at_one` |
| Una intención aprobada nunca se pierde ni se ejecuta dos veces, muera el proceso en el paso que sea (con y sin `recover()`, también muriendo durante la recuperación) | `tests/core/test_orders_crash.py::test_a_crash_at_every_step_never_loses_nor_duplicates_an_approved_intent` (2 casos × 42 puntos) · `tests/core/test_orders_crash.py::test_property_exactly_once_under_repeated_crashes` (Hypothesis) · `tests/core/test_orders_crash.py::test_an_approved_intent_whose_post_never_left_is_placed_once_after_restart` |
| Reprocesar el mismo lote es idempotente: ninguna orden nueva llega al exchange | `tests/core/test_orders_crash.py::test_reprocessing_the_same_batch_is_idempotent` · `tests/core/test_orders_crash.py::test_property_exactly_once_under_repeated_crashes` |
| El freno no se des-dispara solo: ni dentro de la corrida, ni al reiniciar, ni en el lazo en vivo | `tests/core/test_policy_stateful.py::test_policy_machine` (regla `restart`; 56 de 201 historias disparan el freno) · `tests/core/test_wal_replay.py::test_a_sigkill_at_every_durable_write_recovers_exactly_and_keeps_the_breaker` · `tests/core/test_run_autonomous.py::test_a_breaker_tripped_live_survives_a_restart_and_blocks_arming` |
| En vivo, lo que llega al libro cuenta para la tasa y el gasto, una sola vez por origen | `tests/core/test_live.py::test_a_live_fill_counts_against_the_rate_limit` · `tests/core/test_live.py::test_a_live_fill_spends_its_filled_notional_from_the_budget` · `tests/core/test_live.py::test_a_resting_order_is_charged_at_its_intent_notional` · `tests/core/test_live.py::test_a_replayed_tick_is_charged_once` · `tests/core/test_live.py::test_a_denied_or_rejected_step_charges_nothing` · `tests/core/test_run_autonomous.py::test_a_real_live_fill_counts_against_the_rate_limit` |

## 10. Cifras de control y cuadres internos (`control_totals.py`)

Se calculan en `Decimal` y se verifican **en cada corrida** (`Runner.run` → `report.controls` y
`report.discrepancies`; el resumen imprime «cuadres: OK»). Tolerancia: el polvo de 1e-9 que la cartera ya
redondea a cero, o 1e-12 relativo al saldo; cualquier error económico la excede por órdenes de magnitud.

| Cuadre / cifra | Pruebas |
|---|---|
| Por orden: lo que movió la cartera = nocional a precio de referencia + deslizamiento adverso + comisión (en quote o en base) | `tests/core/test_cuadres.py::test_buy_breaks_down_into_reference_notional_slippage_and_quote_fee` · `tests/core/test_cuadres.py::test_sell_breaks_down_into_reference_notional_minus_slippage_and_fee` · `tests/core/test_cuadres.py::test_a_buy_fee_charged_in_base_reduces_the_base_received_not_the_quote` · `tests/core/test_cuadres.py::test_every_simulated_order_adds_up_in_decimal` (Hypothesis) |
| El deslizamiento nunca es a favor (salvo el redondeo de 6 decimales del precio) | `tests/core/test_cuadres.py::test_slippage_within_the_price_quantum_is_not_called_favorable` |
| Una comisión cobrada en base sale de base también en una venta | `tests/core/test_cuadres.py::test_a_sell_fee_charged_in_base_is_debited_from_base_not_vanished` |
| Por corrida: por activo, suma de los llenados = saldo final − inicial, y nada negativo (también con saltos y caídas) | `tests/core/test_cuadres.py::test_runs_through_jumps_and_crashes_add_up` (12 semillas) · `tests/core/test_cuadres.py::test_the_balance_tolerance_is_the_wallets_own_dust_floor` |
| Los llenados del gestor de órdenes cuadran con los saldos del exchange, aun con el lote interrumpido | `tests/core/test_orders_crash.py::test_fills_of_a_crashed_batch_reconcile_with_the_exchange_balances` |
| Cifras de control: compras, ventas, base comprada y vendida, quote gastado y recibido, comisiones en quote y en base, deslizamiento | `tests/core/test_cuadres.py::test_control_totals_of_a_known_book` · `tests/core/test_cuadres.py::test_an_empty_run_has_zero_control_totals_and_adds_up` |
| Control negativo: comisión doble, comisión en la pata equivocada, deslizamiento a favor, llenado perdido, depósito sin registrar, moneda de comisión desconocida, comisión negativa | `tests/core/test_cuadres.py::test_a_defective_executor_is_caught_by_the_runs_own_cuadre` (3 casos) · `tests/core/test_cuadres.py::test_a_lost_fill_an_unbooked_deposit_and_a_negative_balance_are_reported` · `tests/core/test_cuadres.py::test_an_unknown_fee_currency_or_a_negative_fee_is_reported` |

## 11. Oráculo por regla del motor de políticas (`tests/golden/politica_8_reglas.json`)

33 decisiones esperadas escritas a mano (no corriendo el motor), con números exactos en binario en cada
frontera. **Coincidencia medida por regla:** 1 → 3 de 3 · 2 → 4 de 4 · 3 → 4 de 4 · 4 → 3 de 3 · 5 → 6 de 6 ·
6 → 4 de 4 · 7 → 4 de 4 · 8 → 5 de 5 (33 de 33). Control negativo: el motor real sin una regla baja de 100 %
exactamente en esa regla y en ninguna otra.

| Regla | Pruebas |
|---|---|
| Cada regla tiene en el oráculo al menos un caso que aprueba y uno que niega, con su motivo | `tests/core/test_oraculo_politica.py::test_the_oracle_covers_each_rule_with_an_allow_and_a_deny_at_its_boundary` |
| El motor coincide con el oráculo regla por regla | `tests/core/test_oraculo_politica.py::test_the_engine_matches_the_hand_written_oracle_rule_by_rule` |
| Un motor al que le falta una regla falla exactamente esa regla | `tests/core/test_oraculo_politica.py::test_an_engine_missing_one_rule_fails_exactly_that_rule` (8 casos) |

## 12. Banderas: capacidad riesgosa ↔ bandera ↔ prueba

Toda capacidad riesgosa va detrás de una bandera **apagada por omisión**. Los límites seguros son los valores
por omisión del parser (`SAFE_LIMITS` en `scripts/run_autonomous.py`). El único perfil que arma es
`deploy/treasuryforge-scalp.service` (decisión del dueño), y lo hace con cada bandera explícita.

| Capacidad | Bandera (por omisión) | Pruebas |
|---|---|---|
| Operar con dinero real | `--arm` / `--send` (apagadas); `run_live` sin `TF_MODE` explícito → SAFE_HALTED | `tests/core/test_configuracion_segura.py::test_every_script_that_can_place_real_orders_needs_an_explicit_flag_off_by_default` · `tests/core/test_configuracion_segura.py::test_run_live_with_no_configuration_refuses_to_operate` · `tests/core/test_configuracion_segura.py::test_run_autonomous_defaults_are_paper_safe_limits_and_reviewed_markets` |
| Límites altos (tier, topes por operación y por ventana, drawdown, tasa, ventana más corta, edad de datos) | `--allow-high-limits` (apagada): armado sin ella, se niega a arrancar | `tests/core/test_configuracion_segura.py::test_arming_beyond_a_safe_limit_needs_allow_high_limits` (11 casos) |
| Mercados nuevos (fuera de BTC, ETH, SOL) | `--allow-new-markets` (apagada): armado sin ella, la regla 4 sólo permite los revisados | `tests/core/test_configuracion_segura.py::test_new_markets_need_allow_new_markets` · `tests/core/test_run_autonomous.py::test_the_armed_allowlist_is_the_reviewed_markets_unless_opted_in` |
| Datos viejos en el lazo armado (regla 3) | `--max-data-age` = 120 s (subirlo es un límite alto) | `tests/core/test_run_autonomous.py::test_a_stale_bar_is_refused_by_rule_3_in_the_armed_loop` |
| Ningún perfil de prueba o demo puede activar la operación real (CI, Docker, compose, Makefile, imagen de la API, unidades de papel, prueba de humo del VPS) | — | `tests/core/test_configuracion_segura.py::test_no_test_or_demo_profile_can_switch_real_operation_on` · `tests/core/test_configuracion_segura.py::test_the_vps_smoke_test_arms_only_against_the_emulator` · `tests/core/test_configuracion_segura.py::test_demo_code_cannot_import_anything_that_reaches_real_money` |
| El perfil de pruebas no sale a la red (`tests/conftest.py`): un intento falla la prueba aunque el código lo atrape | — | `tests/core/test_configuracion_segura.py::test_the_test_profile_cannot_reach_an_exchange` |
| La unidad en vivo opta explícitamente y pasa la negativa del propio script (un redespliegue no queda detenido) | — | `tests/core/test_configuracion_segura.py::test_the_live_unit_opts_in_explicitly_and_would_start` |
| El preflight de armado ve el freno donde el lazo lo escribe | — | `tests/core/test_preflight_arm.py::test_latch_check_reads_where_the_live_loop_writes` · `tests/core/test_preflight_arm.py::test_arm_preflight_tripped_breaker` |

## 13. Caché de velas (`scripts/_bar_cache.py`, `_gate.py`, `_coinbase.py`, `_klines.py`)

En el paquete no hay caché de precios ni de decisiones (la instantánea del relevo ya pasa por una compuerta de
frescura). Los scripts de investigación guardan velas; su llave incluye la huella del código que transforma.

| Regla | Pruebas |
|---|---|
| La llave lleva mercado, ventana, día UTC de cierre y la huella del código de la transformación | `tests/core/test_cache_velas.py::test_the_key_names_market_window_day_and_code` · `tests/core/test_cache_velas.py::test_same_code_same_day_is_served_from_disk` (2 casos) |
| Barras guardadas por una transformación anterior nunca se sirven | `tests/core/test_cache_velas.py::test_bars_cached_by_an_older_transform_are_never_served` (2 casos) |
| Una ventana que termina otro día se vuelve a bajar | `tests/core/test_cache_velas.py::test_a_window_ending_on_another_day_is_refetched` (2 casos) |
| Un fallo de red (o un mes aún no publicado) no se guarda como «sin datos» | `tests/core/test_cache_velas.py::test_a_network_blip_is_not_cached_as_no_data` (2 casos) · `tests/core/test_cache_velas.py::test_a_month_that_failed_to_download_is_retried_next_run` |
| Cada exchange se lee en su orden documentado de campos | `tests/core/test_cache_velas.py::test_each_venue_row_maps_to_open_high_low_close` (2 casos) |

## 14. Defectos reproducidos en esta ronda → prueba de regresión

| Defecto | Prueba que lo reproduce |
|---|---|
| Tras morir justo después del POST, reenviar el mismo `origin_id` (lo que promete `hl_live_order.py --origin`) colocaba la orden dos veces | `tests/core/test_orders_crash.py::test_resubmit_after_a_crash_right_after_the_post_does_not_place_twice` · `tests/core/test_orders_crash.py::test_a_placing_record_read_back_from_disk_is_unknown_until_reconciled` |
| El primer evento escrito después de una línea rota se perdía | `tests/core/test_journal_wal.py::test_first_event_after_a_torn_write_is_not_lost` |
| La auditoría anunciaba el disparo del freno antes de persistirlo: un SIGKILL entre ambos dejaba el freno libre al recuperar | `tests/core/test_wal_replay.py::test_a_sigkill_at_every_durable_write_recovers_exactly_and_keeps_the_breaker` |
| El lazo autónomo comparaba `state.value` con `"FILLED"`/`"OPEN"` (el enum dice `"filled"`/`"open"`): reglas 6 y 7 inertes en vivo; la prueba vieja lo escondía con un doble | `tests/core/test_run_autonomous.py::test_a_real_live_fill_counts_against_the_rate_limit` · `tests/core/test_run_autonomous.py::test_maybe_execute_policy_allows_and_registers_fill` |
| El lazo autónomo no persistía el ancla ni el freno disparado por una negación: el reinicio los perdía | `tests/core/test_run_autonomous.py::test_a_breaker_tripped_live_survives_a_restart_and_blocks_arming` |
| El preflight de armado leía el freno de un archivo y una llave que nadie escribe | `tests/core/test_preflight_arm.py::test_latch_check_reads_where_the_live_loop_writes` |
| La regla 3 (datos viejos) era inerte en el lazo armado aunque la unidad decía lo contrario | `tests/core/test_run_autonomous.py::test_a_stale_bar_is_refused_by_rule_3_in_the_armed_loop` |
| El supervisor en vivo nunca registraba en la política lo ejecutado | `tests/core/test_live.py::test_a_live_fill_counts_against_the_rate_limit` |
| (latente) Una comisión de venta cobrada en base no salía de ninguna pata | `tests/core/test_cuadres.py::test_a_sell_fee_charged_in_base_is_debited_from_base_not_vanished` |
| La llave del caché de velas no llevaba la huella del código ni el día, y un fallo de red quedaba como «sin datos» | `tests/core/test_cache_velas.py::test_bars_cached_by_an_older_transform_are_never_served` · `tests/core/test_cache_velas.py::test_a_network_blip_is_not_cached_as_no_data` |
| El invariante «el freno no se des-dispara» de la máquina de estados nunca se ejercitaba (ninguna historia disparaba el freno) | `tests/core/test_policy_stateful.py::test_policy_machine` |

## 15. La demo del navegador (`demo/`)

La página corre una copia del motor en JavaScript. Las pruebas abren la página publicable, con sus propias cabeceras, en un
Chrome sin ventana (`tests/demo/browser.py`) y la comparan con el motor de Python.

| Regla | Pruebas |
|---|---|
| La copia decide lo mismo que el motor: mismas decisiones, saldos, piso y sello final en 100 historias de reinicios (96 al azar), en un mercado que se desploma y en otro que sube y baja, con las siete salidas posibles ejercitadas | `tests/demo/test_demo.py::test_the_page_decides_the_same_as_the_engine` |
| Wax no aprueba nada después de frenarse, por más que se reinicie; la copia que olvida, sí | `tests/demo/test_demo.py::test_the_page_decides_the_same_as_the_engine` |
| Lo que se lee en la página (efectivo, tokens, piso, sello, mensaje) es lo que hizo el motor, también al recargar | `tests/demo/test_demo.py::test_the_page_shows_what_the_engine_did` (2 idiomas) |
| Cambiar de idioma conserva la corrida y no cuenta como reinicio; cuando el mercado se acaba, ya no ofrece reiniciar | `tests/demo/test_demo.py::test_changing_language_keeps_the_run_and_is_not_a_restart` · `tests/demo/test_demo.py::test_when_the_market_ends_there_is_nothing_left_to_restart` |
| La bitácora de la página lleva los sellos del motor y señala el primer renglón alterado, aunque una revisión anterior termine después | `tests/demo/test_demo.py::test_the_log_on_the_page_is_sealed_and_finds_the_altered_line` (2 idiomas) |
| El mercado que recorre es el del simulador, no uno escogido a mano | `tests/demo/test_demo.py::test_the_market_of_the_demo_is_the_simulators` |
| Dice lo mismo en los dos idiomas; un idioma que no existe, o un mercado que no llega o que nunca termina de llegar, no dejan la página en blanco | `tests/demo/test_demo.py::test_the_page_says_the_same_in_both_languages` (2 idiomas) · `tests/demo/test_demo.py::test_a_language_that_does_not_exist_does_not_leave_the_page_blank` · `tests/demo/test_demo.py::test_without_its_market_the_page_says_so` (2 casos) |
